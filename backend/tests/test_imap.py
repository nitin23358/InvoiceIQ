"""IMAP poller against a real TLS socket server speaking the IMAP commands the poller uses.

This proves the client code (TLS, login, search, fetch, flags, re-poll). It does not prove anything about a
specific provider such as Gmail (app passwords, folder names, throttling)."""
import re
import socket
import ssl
import threading
from pathlib import Path

import pytest

from app.config import get_settings
from app.ingestion.email_ingest import IMAPPoller
from app.worker import drain

CERTS = Path(__file__).parent / "certs"
MAILS = Path(__file__).resolve().parents[2] / "data" / "emails"


class FakeMailbox:
    def __init__(self, mails: list[bytes], password="app-pw"):
        self.mails, self.seen, self.password, self.log = dict(enumerate(mails, start=1)), set(), password, []
        self.drop_after_fetch = False
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(CERTS / "localhost.pem", CERTS / "localhost.key")
        self.sock = socket.create_server(("localhost", 0))
        self.port = self.sock.getsockname()[1]
        self.ctx = ctx
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                raw, _ = self.sock.accept()
            except OSError:
                return
            try:
                with self.ctx.wrap_socket(raw, server_side=True) as c:
                    self._session(c)
            except (OSError, ssl.SSLError):
                pass

    def _session(self, c):
        f = c.makefile("rb")
        c.sendall(b"* OK ready\r\n")
        while line := f.readline():
            tag, cmd = line.decode().rstrip("\r\n").split(" ", 1)
            up = cmd.upper()
            self.log.append(cmd)
            if up.startswith("CAPABILITY"):
                c.sendall(b"* CAPABILITY IMAP4rev1\r\n")
            elif up.startswith("LOGIN") and self.password not in cmd:
                c.sendall(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials\r\n".encode())
                continue
            elif up.startswith("SELECT"):
                if "Missing" in cmd:
                    c.sendall(f"{tag} NO no such mailbox\r\n".encode())
                    continue
                c.sendall(f"* {len(self.mails)} EXISTS\r\n".encode())
            elif up.startswith("UID SEARCH"):
                c.sendall(f"* SEARCH {' '.join(str(u) for u in self.mails if u not in self.seen)}\r\n".encode())
            elif up.startswith("UID FETCH"):
                uid = int(cmd.split()[2])
                body = self.mails[uid]
                c.sendall(f"* {uid} FETCH (UID {uid} BODY[] {{{len(body)}}}\r\n".encode() + body + b")\r\n")
                if self.drop_after_fetch:
                    c.sendall(f"{tag} OK done\r\n".encode())
                    return  # connection lost before the message can be flagged as seen
            elif up.startswith("UID STORE"):
                self.seen.add(int(re.search(r"STORE (\d+)", up).group(1)))
            elif up.startswith("LOGOUT"):
                c.sendall(f"* BYE\r\n{tag} OK bye\r\n".encode())
                return
            c.sendall(f"{tag} OK done\r\n".encode())


@pytest.fixture()
def mailbox(h, monkeypatch):
    box = FakeMailbox([(MAILS / n).read_bytes() for n in ("E1_technova_invoice.eml", "E4_no_attachment.eml")])
    s = get_settings()
    for k, v in dict(imap_host="localhost", imap_port=box.port, imap_user="ap@kestrel.example", imap_password="app-pw").items():
        monkeypatch.setattr(s, k, v)
    monkeypatch.setenv("SSL_CERT_FILE", str(CERTS / "localhost.pem"))
    yield box
    box.sock.close()


def test_poll_ingests_unseen_mail_end_to_end(h, mailbox):
    r = IMAPPoller().poll_once()
    assert r == {"ok": True, "fetched": 2, "ingested": 2, "duplicates": 0, "errors": []}
    drain()
    emails = {e["status"]: e for e in h.c.get("/api/emails", headers=h.t["viewer"]).json()}
    assert set(emails) == {"PROCESSED", "NO_ATTACHMENTS"} and emails["PROCESSED"]["channel"] == "IMAP"
    assert emails["PROCESSED"]["attachments"][0]["invoice"]["decision"] == "APPROVED"
    assert mailbox.seen == {1, 2}
    assert IMAPPoller().poll_once()["fetched"] == 0


def test_connection_lost_before_flagging_does_not_duplicate(h, mailbox):
    mailbox.drop_after_fetch = True
    assert IMAPPoller().poll_once()["ok"] is False
    mailbox.drop_after_fetch = False
    r = IMAPPoller().poll_once()
    assert r["duplicates"] == 1 and r["ingested"] == 1 and mailbox.seen == {1, 2}
    drain()
    assert h.c.get("/api/invoices", headers=h.t["viewer"]).json()["total"] == 1


def test_untrusted_server_certificate_is_refused_before_the_password_is_sent(h, mailbox, monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE")
    r = IMAPPoller().poll_once()
    assert r["ok"] is False and "CERTIFICATE_VERIFY_FAILED" in r["errors"][0]
    assert not any("LOGIN" in c.upper() for c in mailbox.log)


def test_wrong_password_and_missing_folder_are_reported(h, mailbox, monkeypatch):
    monkeypatch.setattr(get_settings(), "imap_folder", "Missing")
    assert "cannot be opened" in IMAPPoller().poll_once()["errors"][0]
    monkeypatch.setattr(get_settings(), "imap_password", "wrong")
    r = IMAPPoller().poll_once()
    assert r["ok"] is False and "app-pw" not in str(r) and "wrong" not in str(r)
