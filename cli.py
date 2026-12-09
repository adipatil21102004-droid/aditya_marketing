"""Aditya command line.

  python cli.py init                 create the database
  python cli.py create-owner         create the one OWNER account (asks for a password)
  python cli.py seed-demo            add demo users + BrihatLabs brand + sample workflow
  python cli.py scheduler            run the scheduler worker (checks every 60 s)
  python cli.py run-due              one scheduler tick
  python cli.py import-festivals F   load festival dates from a CSV (date,name,kind,region)
  python cli.py gen-key              print a TOKEN_ENCRYPTION_KEY for .env
  python cli.py webhook              WhatsApp Cloud API webhook receiver (records leads only)
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from tara import db
from tara.config import get_settings


def _ask_password(label: str = "Password") -> str:
    pw = getpass.getpass(f"{label} (min 12 chars, letters + numbers): ")
    if pw != getpass.getpass("Repeat: "):
        sys.exit("Passwords do not match.")
    return pw


def cmd_create_owner(a) -> None:
    from tara.security import AuthError, create_owner

    db.init_db()
    email = a.email or input("Owner email: ").strip()
    name = a.name or input("Owner name: ").strip()
    pw = a.password or _ask_password()
    try:
        create_owner(email, name, pw)
    except AuthError as exc:
        sys.exit(str(exc))
    print(f"Owner {email} created.")


def cmd_seed(a) -> None:
    from tara import demo

    db.init_db()
    pw = a.password or _ask_password("Password for the 4 demo users")
    from tara.security import validate_password

    validate_password(pw)
    print("Seeding demo data...")
    demo.seed(pw, with_content=not a.no_content)
    print("Done. Run: streamlit run app.py")


def cmd_scheduler(a) -> None:
    from tara.services.publishing import run_due

    db.init_db()
    s = get_settings()
    print(f"Scheduler running. auto_publish={s.auto_publish} publish_mode={s.publish_mode}. Ctrl+C to stop.")
    while True:
        r = run_due()
        if any(r.values()):
            print(time.strftime("%H:%M:%S"), r)
        time.sleep(a.interval)


def cmd_run_due(a) -> None:
    from tara.services.publishing import run_due

    db.init_db()
    print(run_due())


def cmd_import(a) -> None:
    from tara.services.festivals import import_csv

    db.init_db()
    print(f"Added {import_csv(Path(a.csv))} festival dates.")


def cmd_gen_key(a) -> None:
    from cryptography.fernet import Fernet

    print(Fernet.generate_key().decode())


def cmd_webhook(a) -> None:
    from tara.integrations.whatsapp import verify_signature
    from tara.services.analytics import ingest_whatsapp

    db.init_db()
    s = get_settings()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # Meta verification handshake
            q = parse_qs(urlparse(self.path).query)
            if q.get("hub.mode") == ["subscribe"] and s.whatsapp_verify_token and \
                    q.get("hub.verify_token") == [s.whatsapp_verify_token]:
                self.send_response(200); self.end_headers()
                self.wfile.write(q.get("hub.challenge", [""])[0].encode())
            else:
                self.send_response(403); self.end_headers()

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if not verify_signature(s.whatsapp_app_secret, body, self.headers.get("X-Hub-Signature-256")):
                self.send_response(401); self.end_headers(); return
            n = ingest_whatsapp(json.loads(body or b"{}"))
            self.send_response(200); self.end_headers()
            print(f"stored {n} lead(s)")

    print(f"WhatsApp webhook on :{a.port} (records leads only, never replies)")
    HTTPServer(("0.0.0.0", a.port), H).serve_forever()


def main() -> None:
    p = argparse.ArgumentParser(description="Aditya command line")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(fn=lambda a: (db.init_db(), print("Database ready.")))
    c = sub.add_parser("create-owner"); c.add_argument("--email"); c.add_argument("--name")
    c.add_argument("--password", help="avoid on shared machines; prompts if omitted"); c.set_defaults(fn=cmd_create_owner)
    c = sub.add_parser("seed-demo"); c.add_argument("--password"); c.add_argument("--no-content", action="store_true")
    c.set_defaults(fn=cmd_seed)
    c = sub.add_parser("scheduler"); c.add_argument("--interval", type=int, default=60); c.set_defaults(fn=cmd_scheduler)
    sub.add_parser("run-due").set_defaults(fn=cmd_run_due)
    c = sub.add_parser("import-festivals"); c.add_argument("csv"); c.set_defaults(fn=cmd_import)
    sub.add_parser("gen-key").set_defaults(fn=cmd_gen_key)
    c = sub.add_parser("webhook"); c.add_argument("--port", type=int, default=8787); c.set_defaults(fn=cmd_webhook)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
