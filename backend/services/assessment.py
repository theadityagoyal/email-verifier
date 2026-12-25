"""Advisory delivery evidence. Points are policy weights, never probabilities."""


def assess(item, history=None, domain=None):
    history = history or {}
    latest = history.get("latest")
    trace = item.smtp_diagnostics or {}
    reasons = []
    score = item.score if item.result != "unknown" else None
    action = {"safe": "reviewed", "unsafe": "hold"}.get(item.result, "confirm")
    catch = None
    if item.catch_all:
        catch = {"delivered": "previous_delivery", "hard_bounce": "previous_failure",
                 "soft_bounce": "temporary_failure"}.get(latest, "unconfirmed")
        reasons.append("catch_all_" + catch)
        if score is not None:
            score = min(score, 70 if latest == "delivered" else 50)
        if action != "hold":
            action = "confirm"
    if trace.get("outcome") == "rate_limited":
        action = "retry_later"
        reasons.append("rate_limited")
    if getattr(item, "reason_code", None) == "DNS_UNAVAILABLE":
        action = "retry_later"
        reasons.append("dns_unavailable")
    if trace.get("gateway") and item.result == "safe":
        reasons.append("gateway_response")
        score = min(score, 70) if score is not None else None
        action = "confirm"
    if trace.get("policy_detail") or trace.get("reason") in ("provider_paused", "checks_paused"):
        score = None
        action = "retry_later"
        reasons.append("check_blocked")
    if domain and domain[0] >= 10 and domain[1] * 2 >= domain[0]:
        reasons.append("frequent_domain_bounces")
        if score is not None:
            score = min(score, 60)
        if action == "reviewed":
            action = "confirm"
    if latest == "delivered" and not item.catch_all:
        reasons.append("previous_delivery")
        if item.result == "unsafe":
            reasons.append("conflicting_evidence")
    if latest == "soft_bounce":
        reasons.append("soft_bounce")
        if action != "hold":
            action = "retry_later"
        if score is not None:
            score = min(score, 50)
    for reason, applies in (("disposable", item.disposable), ("hard_bounce", latest == "hard_bounce"),
                            ("complaint", history.get("complaint")), ("trap_report", history.get("trap_report"))):
        if applies:
            reasons.append(reason)
            action = "hold"
            if score is not None:
                score = 0
    return dict(action=action, delivery_score=score, reasons=reasons, catch_all_evidence=catch,
                domain_samples=domain[0] if domain else 0, domain_hard_bounces=domain[1] if domain else 0)
