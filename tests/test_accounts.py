"""auth.mode local: people who sign in to KORA itself. Passwords, sessions, authenticator apps, personal tokens,
the first administrator, and what an administrator may do with accounts."""
import base64, json, shutil, time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).parent.parent
PW = "correct horse battery staple"
BASE = "http://localhost"                     # a password stays on this machine, or travels over HTTPS


@pytest.fixture
def local(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    y = home / "kora.yaml"
    y.write_text(y.read_text().replace("  mode: dev  ", "  mode: local\n  mfa: optional\n  # "))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    monkeypatch.setenv("KORA_KEY_CHAT", "chat-secret-123")
    monkeypatch.setenv("KORA_SECRET_KEY", "k" * 40)
    from kora import accounts, config, gateway
    monkeypatch.setattr(accounts, "SCRYPT_N", 2 ** 14)       # faster; the format carries the cost, so both verify
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    app = create_app(k, start=False)
    yield k, app
    k.store.close()


def browser(app, base=BASE):
    return TestClient(app, base_url=base)


def sign_in(app, user, password=PW, code=None, base=BASE):
    c = browser(app, base)
    r = c.post("/auth/login", json={"user": user, "password": password, **({"code": code} if code else {})})
    assert r.status_code == 200, r.text
    c.headers["X-KORA-CSRF"] = r.json()["csrf"]
    return c


def admin(k, app):
    k.accounts.create(None, "robin", roles=["kora-admin", "manager"], password=PW)
    return sign_in(app, "robin")


def code_for(secret_text: str, at: float | None = None) -> str:
    from kora.accounts import totp
    raw = secret_text.replace(" ", "")
    return totp(base64.b32decode(raw + "=" * (-len(raw) % 8)), int((at or time.time()) // 30))


# ---------------------------------------------------------------------- passwords and codes
def test_password_hash_is_salted_scrypt_and_verifies():
    from kora.accounts import hash_password, verify_password
    a, b = hash_password(PW), hash_password(PW)
    assert a != b and a.startswith("scrypt$32768$8$3$") and PW not in a
    assert verify_password(PW, a) and verify_password(PW, b)
    assert not verify_password(PW + "x", a) and not verify_password("", a)
    for broken in (None, "", "scrypt$1$8$1$AAAA$AAAA", "plain$" + PW, a.replace("$8$", "$9$"), "scrypt$x$8$3$a$b",
                   "scrypt$1048576$8$3$AAAA$AAAA"):                      # a row someone tampered with never costs memory
        assert not verify_password(PW, broken)


def test_totp_matches_the_published_test_values():
    from kora.accounts import totp
    secret = b"12345678901234567890"                                     # RFC 6238, appendix B, SHA-1
    assert [totp(secret, t // 30) for t in (59, 1111111109, 1111111111, 1234567890, 2000000000)] == \
        ["287082", "081804", "050471", "005924", "279037"]


def test_qr_code_has_the_right_shape():
    from kora import qr
    rows = qr.matrix("otpauth://totp/KORA:alex?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=KORA&digits=6&period=30")
    n = len(rows)
    assert n in range(21, 66, 4) and all(len(r) == n and set(r) <= {"0", "1"} for r in rows)
    for x, y in ((0, 0), (n - 7, 0), (0, n - 7)):                          # the three corner marks
        assert rows[y][x:x + 7] == "1111111" and rows[y + 1][x:x + 7] == "1000001" and rows[y + 3][x:x + 7] == "1011101"
    assert rows[6][8:n - 8] == ("10" * n)[:n - 16]                         # the timing line
    with pytest.raises(ValueError):
        qr.matrix("x" * 400)


def test_weak_passwords_are_refused(local):
    k, _ = local
    from kora.accounts import AccountError
    for bad in ("short", "aaaaaaaaaaaaaaaa", "passwort1234", "robin-is-my-name", "x" * 300, 123456789012, ""):
        with pytest.raises(AccountError):
            k.accounts.create(None, "robin", roles=["staff"], password=bad)
    assert k.accounts.count() == 0


# ---------------------------------------------------------------------- the first administrator
def test_first_administrator_needs_the_code_from_the_log(local, caplog):
    k, app = local
    c = browser(app)
    assert c.get("/auth/mode").json() == {"mode": "local", "setup": True, "password_min": 12, "mfa": "optional",
                                         "assistant": False}
    assert c.get("/api/whoami").status_code == 401
    with caplog.at_level("WARNING"):
        k.start(); k.stop()
    code = caplog.text.split("once): ")[1].split()[0]
    assert c.post("/auth/setup", json={"code": "AAAA-BBBB-CCCC", "user": "robin", "password": PW}).status_code == 403
    assert k.accounts.count() == 0
    for bad in ("too short", None):                                       # a refused password does not use the code up
        assert c.post("/auth/setup", json={"code": code, "user": "robin", "password": bad}).status_code == 400
    assert k.accounts.count() == 0
    r = c.post("/auth/setup", json={"code": code.lower(), "user": "Robin", "password": PW})
    assert r.status_code == 200 and r.json()["user"] == "robin" and r.json()["limited"] is None
    c.headers["X-KORA-CSRF"] = r.json()["csrf"]
    me = c.get("/api/whoami").json()
    assert me["user"] == "robin" and me["admin"] is True and me["roles"] == ["kora-admin"]
    # the code is used up, and there is no second "first administrator"
    assert browser(app).post("/auth/setup", json={"code": code, "user": "mallory", "password": PW}).status_code == 403
    assert c.get("/auth/mode").json()["setup"] is False and k.accounts.setup_code() is None
    kinds = [r["kind"] for r in k.store.q("SELECT kind FROM audit ORDER BY id")]
    assert "setup.done" in kinds and "user.created" in kinds and "login.ok" in kinds
    assert code not in json.dumps(k.store.q("SELECT * FROM local_state")) and PW not in json.dumps(k.store.q("SELECT * FROM local_users"))


def test_setup_code_expires(local, monkeypatch):
    k, app = local
    code = k.accounts.setup_code()
    k.store.x("UPDATE local_state SET expires=? WHERE name='setup'", (time.time() - 1,))
    assert browser(app).post("/auth/setup", json={"code": code, "user": "robin", "password": PW}).status_code == 403


# ---------------------------------------------------------------------- signing in
def test_sign_in_sets_a_locked_down_cookie_and_every_failure_reads_the_same(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    k.accounts.create(None, "gone", roles=["staff"], password=PW)
    k.accounts.update("x", "gone", active=False)
    c = browser(app)
    answers = {c.post("/auth/login", json={"user": u, "password": p}).text
               for u, p in (("alex", "wrong password 12"), ("nobody", PW), ("gone", PW), ("alex", ""), ("", ""))}
    assert len(answers) == 1 and "Sign-in failed" in answers.pop()
    r = c.post("/auth/login", json={"user": " Alex ", "password": PW})
    cookie = r.headers["set-cookie"]
    assert r.status_code == 200 and cookie.startswith("kora=") and "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/" in cookie
    assert r.headers["cache-control"] == "no-store"
    assert c.get("/api/whoami").json()["skills"] == ["customer-mail", "stock-keeper"]
    token = r.cookies["kora"]
    stored = json.dumps(k.store.q("SELECT * FROM local_sessions"))
    assert token not in stored and len(token) >= 43                      # 256 random bits; the database holds a hash
    # the audit names the account, never the name somebody typed (it may be a password typed into the wrong field)
    failed = k.store.q("SELECT user, detail FROM audit WHERE kind='login.failed'")
    assert {f["user"] for f in failed} == {"alex", "gone", None} and "nobody" not in json.dumps(failed)


def test_over_https_the_cookie_is_host_bound_and_secure(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    behind = ProxyHeadersMiddleware(app, trusted_hosts="testclient")     # what KORA_TRUSTED_PROXIES switches on for a proxy
    for c in (browser(app, "https://kora.example.com"),
              TestClient(behind, base_url="http://kora.example.com", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9"})):
        r = c.post("/auth/login", json={"user": "alex", "password": PW})
        cookie = r.headers["set-cookie"]
        assert r.status_code == 200 and cookie.startswith("__Host-kora=") and "Secure" in cookie and "Domain" not in cookie
    # over HTTPS the plain cookie name counts for nothing: another host of the domain could have set it
    token = r.cookies["__Host-kora"]
    assert TestClient(app, base_url="https://kora.example.com", cookies={"kora": token}).get("/api/whoami").status_code == 401
    assert TestClient(app, base_url="https://kora.example.com", cookies={"__Host-kora": token}).get("/api/whoami").status_code == 200


def test_a_password_does_not_travel_over_plain_http(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    r = browser(app, "http://kora.example.com").post("/auth/login", json={"user": "alex", "password": PW})
    assert r.status_code == 400 and "HTTPS" in r.json()["detail"] and "set-cookie" not in r.headers
    k.accounts.allow_http = True                                         # auth.allow_http: true, for a closed network
    assert browser(app, "http://kora.example.com").post("/auth/login", json={"user": "alex", "password": PW}).status_code == 200


def test_requests_from_another_site_are_refused(local):
    k, app = local
    c = admin(k, app)
    assert c.post("/v1/admin/users", json={"user": "sam", "roles": ["sales"]}, headers={"X-KORA-CSRF": ""}).status_code == 403
    assert c.post("/v1/admin/users", json={"user": "sam", "roles": ["sales"]}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/v1/admin/users", json={"user": "sam", "roles": ["sales"]}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/auth/logout", json={}, headers={"X-KORA-CSRF": "guess"}).status_code == 403
    assert browser(app).post("/auth/login", json={"user": "robin", "password": PW}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert k.accounts.count() == 1 and c.get("/api/whoami").status_code == 200
    assert c.post("/v1/admin/users", json={"user": "sam", "roles": ["sales"]}, headers={"Origin": "http://localhost"}).status_code == 200


def test_failed_attempts_pause_the_account_and_a_reset_lifts_the_pause(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    c = browser(app)
    for _ in range(5):
        assert c.post("/auth/login", json={"user": "alex", "password": "wrong password 12"}).status_code == 401
    row = k.accounts._user("alex")
    assert row["failed"] == 5 and 25 < row["locked_until"] - time.time() <= 30
    assert c.post("/auth/login", json={"user": "alex", "password": PW}).status_code == 401      # the right one waits too
    k.store.x("UPDATE local_users SET locked_until=? WHERE name='alex'", (time.time() - 1,))
    assert c.post("/auth/login", json={"user": "alex", "password": "wrong password 12"}).status_code == 401
    assert 55 < k.accounts._user("alex")["locked_until"] - time.time() <= 60                    # and each time longer
    temp = k.accounts.reset_password("robin", "alex")["temporary_password"]
    assert k.accounts._user("alex")["locked_until"] is None
    assert c.post("/auth/login", json={"user": "alex", "password": temp}).json()["limited"] == "password"


def test_many_attempts_from_one_address_are_slowed_down(local):
    k, app = local
    c = browser(app)
    codes = [c.post("/auth/login", json={"user": f"nobody{i}", "password": "wrong password 12"}).status_code for i in range(32)]
    assert codes[:30] == [401] * 30 and codes[30:] == [429, 429]


def test_sessions_end_by_time_by_idling_and_by_signing_out(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    c = sign_in(app, "alex")
    k.store.x("UPDATE local_sessions SET seen=?", (time.time() - 61 * 60,))
    assert c.get("/api/whoami").status_code == 401 and k.store.q("SELECT * FROM local_sessions") == []
    c = sign_in(app, "alex")
    k.store.x("UPDATE local_sessions SET expires=?", (time.time() - 1,))
    assert c.get("/api/whoami").status_code == 401
    c, other = sign_in(app, "alex"), sign_in(app, "alex")
    r = c.post("/auth/logout", json={})
    assert r.status_code == 200 and 'kora=""' in r.headers["set-cookie"]
    assert other.get("/api/whoami").status_code == 200
    c = sign_in(app, "alex")
    assert c.post("/auth/logout", json={"everywhere": True}).status_code == 200 and other.get("/api/whoami").status_code == 401


# ---------------------------------------------------------------------- administrators and accounts
def test_administrator_adds_a_user_who_must_change_the_temporary_password(local):
    k, app = local
    c = admin(k, app)
    r = c.post("/v1/admin/users", json={"user": "sam", "display": "Sam Sales", "roles": ["sales"]})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    temp = r.json()["temporary_password"]
    assert len(temp) == 23 and temp not in json.dumps(k.store.q("SELECT * FROM local_users")) and temp not in json.dumps(k.store.q("SELECT * FROM audit"))
    listed = {u["user"]: u for u in c.get("/v1/admin/users").json()["users"]}
    assert listed["sam"]["must_change"] and listed["sam"]["roles"] == ["sales"] and "temporary_password" not in json.dumps(listed)
    s = browser(app)
    r = s.post("/auth/login", json={"user": "sam", "password": temp})
    assert r.json()["limited"] == "password"
    s.headers["X-KORA-CSRF"] = r.json()["csrf"]
    assert s.get("/api/whoami").status_code == 403 and s.post("/api/ask", json={"text": "stock?"}).status_code == 403
    assert s.get("/auth/session").json()["limited"] == "password"
    assert s.post("/auth/password", json={"old": temp, "new": temp}).status_code == 400
    assert s.post("/auth/password", json={"old": "not the old one", "new": PW}).status_code == 403
    before = s.cookies["kora"]
    r = s.post("/auth/password", json={"old": temp, "new": PW})
    assert r.status_code == 200 and r.json()["limited"] is None and s.cookies["kora"] != before       # a new session
    s.headers["X-KORA-CSRF"] = r.json()["csrf"]
    assert s.get("/api/whoami").json()["roles"] == ["sales"]
    assert browser(app).post("/auth/login", json={"user": "sam", "password": temp}).status_code == 401


def test_temporary_password_expires(local):
    k, app = local
    temp = k.accounts.create("robin", "sam", roles=["sales"])["temporary_password"]
    k.store.x("UPDATE local_users SET temp_until=? WHERE name='sam'", (time.time() - 1,))
    assert browser(app).post("/auth/login", json={"user": "sam", "password": temp}).status_code == 401


def test_only_administrators_manage_accounts_and_not_with_a_key_or_token(local, monkeypatch):
    k, app = local
    c = admin(k, app)
    k.accounts.create("robin", "alex", roles=["staff"], password=PW)
    a = sign_in(app, "alex")
    assert a.get("/v1/admin/users").status_code == 403
    assert a.post("/v1/admin/users", json={"user": "eve", "roles": ["kora-admin"]}).status_code == 403
    assert a.post("/v1/admin/users/alex", json={"roles": ["kora-admin"]}).status_code == 403
    assert a.post("/v1/admin/users/robin/reset-password").status_code == 403
    token = c.post("/auth/tokens", json={"name": "laptop", "days": 30}).json()["token"]
    t = TestClient(app, base_url=BASE, headers={"Authorization": "Bearer " + token})
    assert t.get("/v1/admin/users").status_code == 200                   # reading the list is fine
    assert t.post("/v1/admin/users", json={"user": "eve", "roles": ["kora-admin"]}).status_code == 403
    assert t.post("/v1/admin/users/alex/reset-password").status_code == 403
    assert k.accounts._user("eve") is None


def test_roles_are_known_ones_and_nobody_changes_their_own(local):
    k, app = local
    c = admin(k, app)
    assert c.post("/v1/admin/users", json={"user": "sam", "roles": ["superuser"]}).status_code == 400
    assert c.post("/v1/admin/users", json={"user": "Bad Name!", "roles": []}).status_code == 400
    assert c.post("/v1/admin/users", json={"user": "kora-scheduler", "roles": []}).status_code == 409
    assert c.post("/v1/admin/users", json={"user": "sam", "roles": ["sales"]}).status_code == 200
    assert c.post("/v1/admin/users", json={"user": "sam", "roles": ["sales"]}).status_code == 409
    assert c.post("/v1/admin/users/robin", json={"roles": ["kora-admin", "manager", "sales"]}).status_code == 409
    assert c.post("/v1/admin/users/robin", json={"active": False}).status_code == 409
    assert c.post("/v1/admin/users/robin/delete").status_code == 409
    assert c.post("/v1/admin/users/robin", json={"display": "Robin R."}).json()["display"] == "Robin R."
    r = c.post("/v1/admin/users/sam", json={"roles": ["sales", "sales-lead"]})
    assert r.json()["roles"] == ["sales", "sales-lead"]
    assert c.post("/v1/admin/users/nobody", json={"roles": []}).status_code == 404
    kinds = [(r["kind"], json.loads(r["detail"])) for r in k.store.q("SELECT kind, detail FROM audit WHERE kind='user.updated' ORDER BY id")]
    assert kinds[-1][1]["account"] == "sam" and kinds[-1][1]["roles"] == ["sales", "sales-lead"]


def test_the_last_administrator_stays(local):
    k, app = local
    c = admin(k, app)
    k.accounts.create("robin", "lee", roles=["kora-admin"], password=PW)
    lee = sign_in(app, "lee")
    assert lee.post("/v1/admin/users/robin", json={"active": False}).status_code == 200
    assert c.get("/api/whoami").status_code == 401                       # robin's session ended with the account
    from kora.accounts import AccountError
    for change in ({"roles": ["staff"]}, {"active": False}):
        with pytest.raises(AccountError, match="last active administrator"):
            k.accounts.update("somebody else", "lee", **change)
    with pytest.raises(AccountError, match="last active administrator"):
        k.accounts.delete("somebody else", "lee")
    assert lee.post("/v1/admin/users/robin", json={"active": True}).status_code == 200
    assert lee.post("/v1/admin/users/robin/delete").status_code == 200


def test_a_role_that_needs_an_attribute_gets_it_from_the_account(local):
    k, app = local
    c = admin(k, app)
    r = c.post("/v1/admin/users", json={"user": "jo", "roles": ["finance-west"]})
    assert r.status_code == 400 and "region" in r.json()["detail"] and k.accounts._user("jo") is None
    r = c.post("/v1/admin/users", json={"user": "jo", "roles": ["finance-west"], "attrs": {"region": "west"}})
    assert r.status_code == 200
    k.store.x("UPDATE local_users SET must_change=0 WHERE name='jo'")
    assert k.accounts.person("jo").scope == {"region": "west"}
    assert c.post("/v1/admin/users/jo", json={"attrs": {}}).status_code == 400     # the role would lose its limit
    cards = {r["role"]: r for r in c.get("/v1/admin/users").json()["roles"]}
    assert cards["finance-west"]["needs"] == ["region"] and cards["kora-admin"]["admin"] is True


def test_changed_roles_and_a_disabled_account_take_effect_at_once(local):
    k, app = local
    c = admin(k, app)
    k.accounts.create("robin", "sam", roles=["sales"], password=PW)
    s = sign_in(app, "sam")
    assert "quote-writer" in s.get("/api/whoami").json()["skills"]
    c.post("/v1/admin/users/sam", json={"roles": ["staff"]})
    assert "quote-writer" not in s.get("/api/whoami").json()["skills"]
    c.post("/v1/admin/users/sam", json={"active": False})
    assert s.get("/api/whoami").status_code == 401
    assert browser(app).post("/auth/login", json={"user": "sam", "password": PW}).status_code == 401


# ---------------------------------------------------------------------- authenticator apps
def enrol(c, password=PW):
    r = c.post("/auth/mfa/begin", json={"password": password})
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    out = c.post("/auth/mfa/confirm", json={"code": code_for(secret)})
    assert out.status_code == 200, out.text
    return secret, out.json()["recovery_codes"]


def test_authenticator_app_is_asked_for_at_sign_in_and_a_code_counts_once(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    c = sign_in(app, "alex")
    assert c.post("/auth/mfa/begin", json={"password": "not my password"}).status_code == 403
    r = c.post("/auth/mfa/begin", json={"password": PW}).json()
    assert len(r["qr"]) == len(r["qr"][0]) and "uri" not in r
    assert c.post("/auth/mfa/confirm", json={"code": "000000"}).status_code == 403 and not k.accounts._user("alex")["totp_on"]
    secret, recovery = enrol(c)
    row = k.accounts._user("alex")
    raw = secret.replace(" ", "")
    assert row["totp_on"] == 1 and raw not in json.dumps(row) and len(recovery) == 8 and all(r.replace("-", "") not in json.dumps(row) for r in recovery)
    b = browser(app)
    r = b.post("/auth/login", json={"user": "alex", "password": PW})
    assert r.status_code == 401 and r.json()["detail"]["need"] == "code" and "set-cookie" not in r.headers
    assert b.post("/auth/login", json={"user": "alex", "password": PW, "code": "123456"}).status_code == 401
    k.store.x("UPDATE local_users SET totp_last=0, failed=0 WHERE name='alex'")
    good = code_for(secret)
    assert b.post("/auth/login", json={"user": "alex", "password": PW, "code": good}).status_code == 200
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW, "code": good}).status_code == 401     # seen once
    k.store.x("UPDATE local_users SET failed=0, locked_until=NULL WHERE name='alex'")
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW, "code": recovery[0]}).status_code == 200
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW, "code": recovery[0]}).status_code == 401
    assert len(json.loads(k.accounts._user("alex")["recovery"])) == 7


def test_policy_makes_administrators_set_up_the_authenticator_first(local):
    k, app = local
    k.accounts.mfa = "admins"
    k.accounts.create(None, "robin", roles=["kora-admin"], password=PW)
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    assert sign_in(app, "alex").get("/api/whoami").status_code == 200    # not an administrator: no second step needed
    c = browser(app)
    r = c.post("/auth/login", json={"user": "robin", "password": PW})
    assert r.json()["limited"] == "mfa"
    c.headers["X-KORA-CSRF"] = r.json()["csrf"]
    assert c.get("/v1/admin/users").status_code == 403 and c.get("/api/whoami").status_code == 403
    enrol(c)
    assert c.get("/v1/admin/users").status_code == 200
    assert c.post("/auth/mfa/disable", json={"password": PW}).status_code == 409       # the policy keeps it on
    # a role change that makes somebody an administrator asks for the authenticator at the next request
    a = sign_in(app, "alex")
    c.post("/v1/admin/users/alex", json={"roles": ["staff", "kora-admin"]})
    assert a.get("/v1/admin/users").status_code == 403 and a.get("/auth/session").json()["limited"] == "mfa"


def test_administrator_removes_a_lost_authenticator(local):
    k, app = local
    c = admin(k, app)
    k.accounts.create("robin", "alex", roles=["staff"], password=PW)
    a = sign_in(app, "alex")
    enrol(a)
    assert c.post("/v1/admin/users/alex/reset-mfa").status_code == 200
    assert a.get("/api/whoami").status_code == 401
    assert sign_in(app, "alex").get("/auth/session").json()["mfa"] is False
    enrol(c)
    assert c.post("/v1/admin/users/robin/reset-mfa").status_code == 409  # not one's own, that is the account dialog
    assert c.post("/auth/mfa/disable", json={"password": PW}).status_code == 200


def test_authenticator_secret_needs_a_key_with_a_database_server(local, monkeypatch):
    k, _ = local
    from kora.accounts import AccountError
    monkeypatch.delenv("KORA_SECRET_KEY")
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    if k.store.kind == "sqlite":                                          # one installation: a key file next to the database
        k.accounts.mfa_begin("alex", PW)
        key = k.cfg.database.parent / "secret.key"
        assert key.stat().st_size == 32 and oct(key.stat().st_mode)[-3:] == "600"
    monkeypatch.setattr(type(k.store), "kind", property(lambda s: "postgres"))
    with pytest.raises(AccountError, match="KORA_SECRET_KEY"):
        k.accounts.mfa_begin("alex", PW)
    monkeypatch.setenv("KORA_SECRET_KEY", "short")
    with pytest.raises(AccountError, match="32 characters"):
        k.accounts.mfa_begin("alex", PW)


# ---------------------------------------------------------------------- tokens and trusted systems
def test_personal_token_acts_as_the_person_and_can_be_revoked(local):
    k, app = local
    k.accounts.create(None, "sam", roles=["sales"], password=PW)
    c = sign_in(app, "sam")
    assert c.post("/auth/tokens", json={"name": "", "days": 30}).status_code == 400
    assert c.post("/auth/tokens", json={"name": "cli", "days": 5000}).status_code == 400
    made = c.post("/auth/tokens", json={"name": "cli", "days": 30}).json()
    token = made["token"]
    assert token.startswith("kora_pat_") and token not in json.dumps(k.store.q("SELECT * FROM local_tokens"))
    assert [t["name"] for t in c.get("/auth/session").json()["tokens"]] == ["cli"] and "hash" not in c.get("/auth/session").text
    t = TestClient(app, base_url=BASE, headers={"Authorization": "Bearer " + token})
    me = t.get("/api/whoami").json()
    assert me["user"] == "sam" and me["via"] == "token:cli" and "quote-writer" in me["skills"]
    assert t.post("/api/ask", json={"text": "How many Tamagotchi are in stock?"}).status_code == 200     # no CSRF token needed: no cookie
    assert TestClient(app, base_url=BASE, headers={"Authorization": "Bearer kora_pat_" + "a" * 43}).get("/api/whoami").status_code == 401
    k.store.x("UPDATE local_tokens SET expires=?", (time.time() - 1,))
    assert t.get("/api/whoami").status_code == 401
    k.store.x("UPDATE local_tokens SET expires=?", (time.time() + 60,))
    assert c.post(f"/auth/tokens/{made['id']}/revoke").status_code == 200 and t.get("/api/whoami").status_code == 401
    token = c.post("/auth/tokens", json={"name": "cli", "days": 30}).json()["token"]
    k.accounts.reset_password("robin", "sam")                            # a reset ends tokens too
    assert TestClient(app, base_url=BASE, headers={"Authorization": "Bearer " + token}).get("/api/whoami").status_code == 401


def test_trusted_system_names_a_local_person_and_gets_that_persons_roles(local):
    k, app = local
    k.accounts.create(None, "sam", roles=["sales"], password=PW)
    c = TestClient(app, base_url=BASE, headers={"X-API-Key": "chat-secret-123"})
    me = c.get("/api/whoami", headers={"X-KORA-On-Behalf-Of": "sam"}).json()
    assert me["user"] == "sam" and me["roles"] == ["sales"] and me["via"] == "chat-assistant"
    assert c.get("/api/whoami", headers={"X-KORA-On-Behalf-Of": "alex"}).status_code == 403      # a demo user is nobody here
    k.accounts.update("robin", "sam", active=False)
    assert c.get("/api/whoami", headers={"X-KORA-On-Behalf-Of": "sam"}).status_code == 403
    from kora.access import AccessDenied
    with pytest.raises(AccessDenied):
        k.access.person_now("sam")                                       # steps that waited for an approval do not run
    assert k.access.person_now("kora-scheduler") is None and k.access.person_now("reporting-tool") is None


def test_dev_header_counts_for_nothing_in_local_mode(local):
    k, app = local
    k.accounts.create(None, "robin", roles=["kora-admin"], password=PW)
    c = browser(app)
    assert c.get("/api/whoami", headers={"X-KORA-User": "robin"}).status_code == 401
    assert c.get("/api/dev-users").json() == []
    assert c.get("/api/whoami", headers={"Authorization": "Bearer not-a-token"}).status_code == 401


# ---------------------------------------------------------------------- other modes, configuration, command line
def test_other_modes_list_people_read_only(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home)); monkeypatch.setenv("KORA_ENGINE", "offline")
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    c = TestClient(create_app(k, start=False))
    assert c.get("/auth/mode").json() == {"mode": "dev", "setup": False, "password_min": None, "mfa": None,
                                         "assistant": False}
    r = c.get("/v1/admin/users", headers={"X-KORA-User": "robin"}).json()
    assert r["manage"] is False and r["source"] == "file" and {u["user"] for u in r["users"]} >= {"alex", "robin"}
    assert c.get("/v1/admin/users", headers={"X-KORA-User": "alex"}).status_code == 403
    assert c.post("/v1/admin/users", json={"user": "eve", "roles": []}, headers={"X-KORA-User": "robin"}).status_code == 404
    assert c.post("/auth/login", json={"user": "robin", "password": PW}).status_code == 404
    k.store.close()


def test_configuration_keys_for_local_mode_are_checked():
    from kora import schema
    ok = schema.kora_yaml({"auth": {"mode": "local", "mfa": "all", "session_hours": 8, "idle_minutes": 30, "password_min": 14}})
    assert ok["auth"]["mfa"] == "all"
    schema.kora_yaml({"auth": {"mode": "local", "mfa": False}})          # YAML reads a bare `off` as false
    for bad in ({"mode": "local", "mfa": "sometimes"}, {"mode": "local", "password_min": 6}, {"mode": "local", "session_hours": 0},
                {"mode": "local", "idle_minutes": True}, {"mode": "dev", "mfa": "all"}, {"mode": "locl"}, {"mode": "local", "mfa_policy": "all"},
                {"mode": "oidc", "issuer": "i", "audience": "a", "jwks_url": "u", "allow_http": True}):
        with pytest.raises(ValueError):
            schema.kora_yaml({"auth": bad})


def test_local_mode_needs_an_administrator_role(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    (home / "kora.yaml").write_text((home / "kora.yaml").read_text().replace("  mode: dev  ", "  mode: local\n  # "))
    (home / "roles.yaml").write_text((home / "roles.yaml").read_text().replace("    admin: true\n", ""))
    monkeypatch.setenv("KORA_HOME", str(home)); monkeypatch.setenv("KORA_ENGINE", "offline")
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    with pytest.raises(RuntimeError, match="needs a role with admin: true"):
        Kora(config.load(home))


def test_command_line_adds_the_first_user_and_resets_a_password(local, capsys):
    k, app = local
    from kora import cli
    cli.main(["user", "list"])
    assert "no user yet" in capsys.readouterr().out
    cli.main(["user", "setup-code"])
    assert "setup code" in capsys.readouterr().out
    cli.main(["user", "add", "robin", "--role", "kora-admin", "--display", "Robin"])
    temp = capsys.readouterr().out.strip().split(": ")[-1]
    assert browser(app).post("/auth/login", json={"user": "robin", "password": temp}).json()["limited"] == "password"
    cli.main(["user", "reset", "robin"])
    again = capsys.readouterr().out.strip().split(": ")[-1]
    assert again != temp and browser(app).post("/auth/login", json={"user": "robin", "password": temp}).status_code == 401
    cli.main(["user", "list"])
    assert "robin" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="last active administrator"):
        cli.main(["user", "disable", "robin"])
    with pytest.raises(SystemExit, match="unknown role"):
        cli.main(["user", "add", "sam", "--role", "nope"])
    cli.main(["user", "setup-code"])
    assert "there are users already" in capsys.readouterr().out


# ---------------------------------------------------------------------- what an independent review found (1.12.0)
def burst(n, fn):
    """Run fn(i) n times at the same moment; returns what each call gave or raised."""
    import threading
    gate, out = threading.Barrier(n), [None] * n

    def run(i):
        gate.wait()
        try:
            out[i] = fn(i)
        except Exception as e:
            out[i] = e
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    return out


def test_a_burst_of_wrong_passwords_does_not_get_past_the_pause(local, monkeypatch):
    k, _ = local
    a = k.accounts
    a.create(None, "alex", roles=["staff"], password=PW)
    tried, real = [], a._verify
    monkeypatch.setattr(a, "_verify", lambda pw, stored: (tried.append(stored is not None), real(pw, stored))[1])
    out = burst(40, lambda i: a.login("alex", f"wrong password {i:03d}", address=f"198.51.100.{i}"))
    row = a._user("alex")
    assert all(getattr(e, "status", None) in (401, 429) for e in out)
    assert sum(tried) == 5 and row["failed"] == 5 and row["locked_until"] > time.time()     # five guesses, as one after the other
    with pytest.raises(Exception):
        a.login("alex", PW, address="203.0.113.1")                       # the pause holds for the right password too


def test_a_burst_of_wrong_codes_is_counted_in_full(local):
    k, app = local
    a = k.accounts
    a.create(None, "alex", roles=["staff"], password=PW)
    c = sign_in(app, "alex")
    secret = c.post("/auth/mfa/begin", json={"password": PW}).json()["secret"]
    assert c.post("/auth/mfa/confirm", json={"code": code_for(secret)}).status_code == 200
    burst(30, lambda i: a.login("alex", PW, code=f"{i:06d}", address=f"198.51.100.{i}"))
    row = a._user("alex")
    assert row["failed"] == 5 and row["locked_until"] > time.time()
    # the count goes up in the database: twenty attempts that all read the same old row still count as twenty
    a.store.x("UPDATE local_users SET failed=0, locked_until=NULL WHERE name='alex'")
    stale = a._user("alex")
    burst(20, lambda i: a._failed(stale, "password", counts=True))
    assert a._user("alex")["failed"] == 20 and a._user("alex")["locked_until"] > time.time()


def test_a_password_too_long_to_be_one_does_nothing_to_the_account(local, monkeypatch):
    k, app = local
    a = k.accounts
    a.create(None, "alex", roles=["staff"], password=PW)
    work = []
    real = a._verify
    monkeypatch.setattr(a, "_verify", lambda pw, stored: (work.append(1), real(pw, stored))[1])
    for _ in range(8):
        assert browser(app).post("/auth/login", json={"user": "alex", "password": "x" * 300}).status_code == 401
        assert browser(app).post("/auth/login", json={"user": "Alex Example!", "password": PW}).status_code == 401
    assert not work and a._user("alex")["failed"] == 0 and a._user("alex")["locked_until"] is None
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW}).status_code == 200


def test_a_browser_that_signed_in_before_is_not_locked_out_by_strangers(local):
    k, app = local
    a = k.accounts
    a.create(None, "alex", roles=["staff"], password=PW)
    a.create(None, "sam", roles=["sales"], password=PW)
    mine = browser(app)
    r = mine.post("/auth/login", json={"user": "alex", "password": PW})
    mark = [h for h in r.headers.get_list("set-cookie") if h.startswith("kora-device=")][0]
    assert "HttpOnly" in mark and "SameSite=strict" in mark and "device" not in r.json()
    value = mine.cookies["kora-device"]
    assert value not in json.dumps(k.store.q("SELECT * FROM local_devices"))          # stored as a hash
    assert TestClient(app, base_url=BASE, cookies={"kora-device": value}).get("/api/whoami").status_code == 401   # opens nothing alone
    for _ in range(5):                                                   # somebody who knows the name pauses the account
        assert browser(app).post("/auth/login", json={"user": "alex", "password": "wrong password 1"}).status_code == 401
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW}).status_code == 401
    theirs = browser(app)
    assert theirs.post("/auth/login", json={"user": "sam", "password": PW}).status_code == 200
    assert theirs.post("/auth/login", json={"user": "alex", "password": PW}).status_code == 401      # the mark of another account
    mine.cookies.delete("kora")
    assert mine.post("/auth/login", json={"user": "alex", "password": PW}).status_code == 200        # alex's own browser gets in
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW}).status_code == 401   # the pause stays for others
    # the mark is no way around the limit: ten wrong passwords with it and it is forgotten
    for _ in range(10):
        assert mine.post("/auth/login", json={"user": "alex", "password": "wrong password 2"}).status_code == 401
    assert not k.store.q("SELECT id FROM local_devices WHERE user='alex'")
    assert mine.post("/auth/login", json={"user": "alex", "password": PW}).status_code == 401
    a.reset_password("robin", "sam")
    assert not k.store.q("SELECT id FROM local_devices WHERE user='sam'")           # a reset forgets the browsers too


def test_signing_in_correctly_many_times_is_not_counted_as_attempts(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    assert all(browser(app).post("/auth/login", json={"user": "alex", "password": PW}).status_code == 200 for _ in range(35))
    assert len(k.store.q("SELECT id FROM local_devices WHERE user='alex'")) == 10      # ten browsers are remembered


def test_attempts_are_counted_per_address_and_the_list_stays_small(local, monkeypatch):
    from kora import accounts
    assert accounts.network("2001:db8:1:2::5") == accounts.network("2001:db8:1:2:ffff::9") == "2001:db8:1:2::"
    assert accounts.network("2001:db8:1:3::5") != accounts.network("2001:db8:1:2::5")
    assert accounts.network("192.0.2.7") == accounts.network("::ffff:192.0.2.7") == "192.0.2.7"
    assert accounts.network("testclient") == "testclient" and accounts.network("") == "?"
    k, _ = local
    monkeypatch.setattr(accounts, "MAX_KEYS", 50)
    for i in range(400):
        k.accounts._take(f"a:{i}", 30, 300)
    assert len(k.accounts._tries) <= 51


def test_an_attempt_during_a_pause_is_written_down(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    for _ in range(6):
        browser(app).post("/auth/login", json={"user": "alex", "password": "wrong password 1"})
    reasons = [json.loads(r["detail"]).get("reason") for r in k.store.q("SELECT detail FROM audit WHERE kind='login.failed' ORDER BY id")]
    assert reasons == ["password"] * 5 + ["paused"]


def test_a_disabled_account_is_not_revived_by_users_in_kora_yaml(local):
    k, app = local
    from kora import schema
    from kora.access import AccessDenied
    k.accounts.create(None, "sam", roles=["sales"], password=PW)
    k.cfg.users = {"sam": {"groups": ["TR-Finance", "TR-Managers", "TR-KORA-Admins"]}, "reporting-tool": {"groups": ["TR-Finance"]}}
    c = TestClient(app, base_url=BASE, headers={"X-API-Key": "chat-secret-123", "X-KORA-On-Behalf-Of": "sam"})
    assert c.get("/api/whoami").json()["roles"] == ["sales"]             # the account counts, not the entry
    k.accounts.update("robin", "sam", active=False)
    assert c.get("/api/whoami").status_code == 403
    with pytest.raises(AccessDenied):
        k.access.person_now("sam")
    k.accounts.delete("robin", "sam")
    assert c.get("/api/whoami").status_code == 403
    assert k.access.person_now("reporting-tool") is not None             # a technical user of a key keeps its entry
    wrong = [p for p in schema.problems(k.cfg, k.skills) if "users:" in p]
    assert len(wrong) == 1 and "sam" in wrong[0] and "reporting-tool" not in wrong[0]


def test_a_trusted_system_cannot_act_for_an_account_that_is_not_ready(local):
    k, app = local
    a = k.accounts
    a.mfa = "admins"
    a.create(None, "robin", roles=["kora-admin"], password=PW)           # an administrator without the authenticator
    a.create(None, "sam", roles=["sales"])                               # still on the temporary password
    a.create(None, "alex", roles=["staff"], password=PW)
    c = TestClient(app, base_url=BASE, headers={"X-API-Key": "chat-secret-123"})
    assert c.get("/api/whoami", headers={"X-KORA-On-Behalf-Of": "alex"}).status_code == 200
    for name in ("robin", "sam"):
        assert c.get("/api/whoami", headers={"X-KORA-On-Behalf-Of": name}).status_code == 403
        assert c.get("/v1/admin/users", headers={"X-KORA-On-Behalf-Of": name}).status_code == 403


def test_recovery_codes_are_stored_with_a_key(local):
    import hashlib
    k, app = local
    a = k.accounts
    a.create(None, "alex", roles=["staff"], password=PW)
    c = sign_in(app, "alex")
    secret = c.post("/auth/mfa/begin", json={"password": PW}).json()["secret"]
    codes = c.post("/auth/mfa/confirm", json={"code": code_for(secret)}).json()["recovery_codes"]
    stored = json.loads(a._user("alex")["recovery"])
    plain = codes[0].replace("-", "")
    assert len(stored) == 8 and hashlib.sha256(("rc:" + plain).encode()).hexdigest() not in stored     # not guessable from a copy
    assert a._rc(codes[0]) in stored and a._rc(plain.upper()) in stored
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW, "code": codes[0].upper()}).status_code == 200
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW, "code": codes[0]}).status_code == 401


def test_two_administrators_cannot_take_the_right_from_each_other_at_once(local):
    from kora.accounts import AccountError
    k, _ = local
    a = k.accounts
    a.create(None, "robin", roles=["kora-admin"], password=PW)
    a.create(None, "kim", roles=["kora-admin"], password=PW)
    for way in ("roles", "active", "delete"):
        for _ in range(8):
            def go(i, way=way):
                by, other = ("robin", "kim") if i else ("kim", "robin")
                return a.delete(by, other) if way == "delete" else a.update(by, other, **({"roles": ["staff"]} if way == "roles" else {"active": False}))
            out = burst(2, go)
            assert sum(isinstance(o, AccountError) for o in out) == 1 and a._admins() == 1, (way, out)
            for name in ("robin", "kim"):                                # back to two administrators
                if a._user(name) is None:
                    a.create(None, name, roles=["kora-admin"], password=PW)
                a.store.x("UPDATE local_users SET roles=?, active=1 WHERE name=?", (json.dumps(["kora-admin"]), name))


def test_two_administrators_adding_the_same_name_get_one_account(local):
    from kora.accounts import AccountError
    k, _ = local
    out = burst(6, lambda i: k.accounts.create("robin", "newone", roles=["staff"]))
    assert sum(isinstance(o, dict) for o in out) == 1 and all(isinstance(o, (dict, AccountError)) for o in out)


def test_a_password_with_letters_beyond_ascii_can_be_changed(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    c = sign_in(app, "alex")
    new = "Grüße aus Köln am Rhein"
    r = c.post("/auth/password", json={"old": PW, "new": new})
    assert r.status_code == 200, r.text
    c.headers["X-KORA-CSRF"] = r.json()["csrf"]
    assert c.post("/auth/password", json={"old": new, "new": new}).status_code == 400            # the same again is refused, not an error
    assert sign_in(app, "alex", new).get("/api/whoami").status_code == 200
    secret = c.post("/auth/mfa/begin", json={"password": new}).json()["secret"]
    wide = "".join(chr(0xFF10 + int(d)) for d in code_for(secret))                                # full-width digits
    assert c.post("/auth/mfa/confirm", json={"code": wide}).status_code == 403
    assert c.post("/auth/mfa/confirm", json={"code": code_for(secret)}).status_code == 200
    assert browser(app).post("/auth/login", json={"user": "alex", "password": new, "code": wide}).status_code == 401
    assert k.accounts._user("alex")["failed"] == 1                                               # a wrong code like any other


def test_the_code_that_set_up_the_authenticator_does_not_sign_in(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    c = sign_in(app, "alex")
    secret = c.post("/auth/mfa/begin", json={"password": PW}).json()["secret"]
    ahead = code_for(secret, time.time() + 30)                           # a phone whose clock runs half a minute fast
    assert c.post("/auth/mfa/confirm", json={"code": ahead}).status_code == 200
    assert browser(app).post("/auth/login", json={"user": "alex", "password": PW, "code": ahead}).status_code == 401


def test_a_wrong_key_setting_is_not_counted_as_a_wrong_code(local, monkeypatch):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    c = sign_in(app, "alex")
    secret = c.post("/auth/mfa/begin", json={"password": PW}).json()["secret"]
    assert c.post("/auth/mfa/confirm", json={"code": code_for(secret)}).status_code == 200
    monkeypatch.setenv("KORA_SECRET_KEY", "short")
    r = browser(app).post("/auth/login", json={"user": "alex", "password": PW, "code": "123456"})
    assert r.status_code == 503 and k.accounts._user("alex")["failed"] == 0


def test_an_account_cannot_take_the_name_a_key_acts_under(local):
    from kora.accounts import AccountError
    k, _ = local
    k.cfg.api_keys.append({"name": "erp", "user": "svc-erp", "key_env": "KORA_KEY_ERP"})
    for name in ("svc-erp", "erp", "reporting-tool", "chat-assistant", "kora-scheduler"):
        with pytest.raises(AccountError, match="technical"):
            k.accounts.create("robin", name, roles=["staff"])


def test_nobody_changes_their_own_attributes(local):
    k, app = local
    c = admin(k, app)
    k.accounts.create("robin", "kim", roles=["staff"], password=PW)
    assert c.post("/v1/admin/users/robin", json={"attrs": {"cost_center": "9999"}}).status_code == 409
    assert c.post("/v1/admin/users/robin", json={"display": "Robin R.", "attrs": {}}).status_code == 200      # unchanged attributes are fine
    assert c.post("/v1/admin/users/kim", json={"attrs": {"cost_center": "4711"}}).status_code == 200


def test_a_cookie_counts_only_under_its_exact_name(local):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    token = browser(app, "https://kora.example.com").post("/auth/login", json={"user": "alex", "password": PW}).cookies["__Host-kora"]
    def get(header):
        return TestClient(app, base_url="https://kora.example.com").get("/api/whoami", headers={"Cookie": header}).status_code
    assert get(f"__Host-kora={token}") == 200 and get(f"a=1; __Host-kora={token}; b=2") == 200
    for lead in (b"\xa0", b"\x85", b"\x1f"):                             # a name that only looks right after tidying up
        assert get(lead + f"__Host-kora={token}".encode()) == 401
    assert get(f"__Host-kora=planted; __Host-kora={token}") == 401         # twice: which one would count?
    assert get(f"__host-kora={token}") == 401 and get(f"kora={token}") == 401


def test_headers_anybody_can_send_do_not_make_a_request_safe(local, monkeypatch, caplog):
    k, app = local
    k.accounts.create(None, "alex", roles=["staff"], password=PW)
    body = {"user": "alex", "password": PW}
    # "I came over HTTPS" from somebody KORA does not know as its proxy
    r = browser(app, "http://kora.example.com").post("/auth/login", json=body, headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 400 and "set-cookie" not in r.headers
    # a proxy in front, plain HTTP behind it: the address says localhost, the forwarding header says it is not this machine
    with caplog.at_level("WARNING", logger="kora.server"):
        r = browser(app).post("/auth/login", json=body, headers={"X-Forwarded-For": "203.0.113.9"})
        browser(app).post("/auth/login", json=body, headers={"X-Forwarded-For": "203.0.113.10"})
    assert r.status_code == 400 and caplog.text.count("KORA_TRUSTED_PROXIES") == 1           # said once, not at every request
    # another site cannot name itself as the host
    r = browser(app).post("/auth/login", json=body, headers={"Origin": "http://evil.example", "X-Forwarded-Host": "evil.example"})
    assert r.status_code == 403
    # with KORA_PUBLIC_URL that address alone is the own site
    from kora.server import create_app
    monkeypatch.setenv("KORA_PUBLIC_URL", "https://kora.example.com")
    fixed = create_app(k, start=False)
    for origin, want in (("https://kora.example.com", 200), ("https://other.example.com", 403)):
        r = TestClient(fixed, base_url="https://other.example.com").post("/auth/login", json=body, headers={"Origin": origin})
        assert r.status_code == want, (origin, r.text)


def test_key_file_stays_out_of_the_repository_and_the_image():
    assert "secret.key" in (ROOT / ".gitignore").read_text() and "secret.key" in (ROOT / ".dockerignore").read_text()
