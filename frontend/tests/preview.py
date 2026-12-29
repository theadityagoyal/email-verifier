"""Local-only responsive QA fixture. Run after building with VITE_API_URL empty."""
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
import json
from urllib.parse import urlsplit

root = Path(__file__).resolve().parents[1] / "dist"
data = dict(checked=450, unknown=45, limited=18, paused=10, unknown_pct=10)
fixtures = {
    "auth/me": dict(email="qa@example.org", organization_id=1, organization="Demo", role="admin"),
    "tools/benchmark": dict(providers={k:data for k in ["Google","Microsoft","Yahoo","Other or missing"]},
                            outcomes=dict(unsafe_delivered=2),comparable=100,agreement_pct=97,safe_bounce_pct=1),
    "tools/providers": [dict(provider="Google", addresses=450, safe=405, unknown=45, limited=18, cooldown=15, capacity=3)],
    "admin/smtp-health": dict(paused=False, providers=[]),
    "notifications/unread-count": dict(unread_count=0),
    "tools/connectors": [],
    "tools/sync-status": {},
    "tools/suppressions": dict(items=[],more=False),
    "tools/quality": dict(name="sample.csv",total=450,counts=dict(safe=405,unknown=45),limited=18,
                          quality_score=90,safe_share=90,coverage=90,typos=2,suppressed=0,duplicates=5),
    "jobs/demo": dict(job_id="demo",file_name="sample.csv",total=450),
}


class Preview(SimpleHTTPRequestHandler):
    def __init__(self, *args):
        super().__init__(*args, directory=str(root))

    def do_GET(self):
        path = urlsplit(self.path).path
        mime = "text/html"
        if path == "/":
            body = """<style>body{margin:0;background:#ddd}iframe{transform-origin:top left;border:0;position:absolute}</style>
            <iframe style="width:390px;height:844px;transform:scale(.8)" src="/tools?tab=providers"></iframe>
            <iframe style="left:320px;width:1366px;height:950px;transform:scale(.65)" src="/tools?tab=providers"></iframe>"""
        elif path == "/tools":
            body = (root/"index.html").read_text(encoding="utf8").replace("<head>", """<head>
                <meta http-equiv="Content-Security-Policy" content="connect-src 'self'">
                <script>sessionStorage.setItem('workspaceToken','local-fixture')</script>""")
        elif path.startswith("/api/v1/"):
            mime = "application/json"
            item = fixtures.get(path[8:])
            body = json.dumps(item)
        elif path.startswith("/assets/"):
            return super().do_GET()
        else:
            return self.send_error(404)
        self.send_response(200 if body != "null" else 404)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 4179), Preview).serve_forever()
