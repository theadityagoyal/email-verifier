import pandas as pd
import re


_METADATA = re.compile(r"\b(status|score|verified|verification|validity|validation|opt out|bounce|sent|opened)\b")
_LABELS = (r"^email$", r"^e mail$", r"\be ?mail\b", r"\bmail\b")


def email_column_index(header, rows) -> int:
    """Use the same positional selection for uploads, split previews and exports."""
    labels = [re.sub(r"[_-]+", " ", str(name).strip().lower()) for name in header]
    candidates = [i for i, label in enumerate(labels) if not _METADATA.search(label)]
    for pattern in _LABELS:
        for i in candidates:
            if "@" not in labels[i] and re.search(pattern, labels[i]):
                return i

    # Sample non-empty cells, even when the first rows have missing addresses.
    remaining = dict.fromkeys(candidates, 10)
    for row in rows:
        for i in tuple(remaining):
            if i >= len(row) or pd.isna(row[i]) or not str(row[i]).strip():
                continue
            if "@" in str(row[i]):
                if "@" in labels[i]:
                    raise ValueError("Add an email header above the first address.")
                return i
            remaining[i] -= 1
            if remaining[i] == 0:
                del remaining[i]
        if not remaining:
            break
    raise ValueError("No column resembling an e-mail address found.")


def detect_email_column(df: pd.DataFrame) -> str:
    if df.empty:
        raise ValueError("DataFrame is empty")
    return df.columns[email_column_index(df.columns, df.itertuples(index=False, name=None))]


def unique_upload_emails(df: pd.DataFrame, email_col: str) -> tuple[list[str], int]:
    from validators.syntax_validator import canonical_email
    series = df[email_col].dropna().astype(str).str.strip().str.lower()
    addresses = series[series.str.contains("@")]
    unique = list(dict.fromkeys(map(canonical_email, addresses.unique())))
    return unique, len(addresses) - len(unique)
