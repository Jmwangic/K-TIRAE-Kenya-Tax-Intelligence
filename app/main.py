import base64
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

import psycopg
from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from psycopg.rows import dict_row

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/kra_anomaly",
)

app = FastAPI(title="KRA Tax Anomaly API", version="0.1.0")
SESSION_COOKIE = "admin_session"
SESSION_MAX_AGE = 8 * 60 * 60
PASSWORD_ITERATIONS = 310_000


def get_connection():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def hash_password(password: str) -> str:
  salt = secrets.token_bytes(16)
  digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ITERATIONS)
  return f"{PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
  try:
    iterations_text, salt_hex, expected_hex = stored_hash.split("$", 2)
    iterations = int(iterations_text)
    if iterations < 100_000 or iterations > 2_000_000:
      return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), iterations)
    return hmac.compare_digest(actual.hex(), expected_hex)
  except (ValueError, TypeError):
    return False


def encode_session(username: str, role: str = "administrator") -> str:
  secret = os.environ.get("ADMIN_SESSION_SECRET", "").encode()
  if len(secret) < 32:
    raise HTTPException(status_code=503, detail="User sessions are not configured")
  payload = json.dumps(
    {"username": username, "role": role, "exp": int(time.time()) + SESSION_MAX_AGE}
  ).encode()
  encoded = base64.urlsafe_b64encode(payload).rstrip(b"=")
  signature = hmac.new(secret, encoded, hashlib.sha256).digest()
  return f"{encoded.decode()}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def decode_session(token: str) -> str | None:
  identity = decode_session_identity(token)
  return identity[0] if identity else None


def decode_session_identity(token: str) -> tuple[str, str] | None:
  secret = os.environ.get("ADMIN_SESSION_SECRET", "").encode()
  if len(secret) < 32:
    return None
  try:
    payload_part, signature_part = token.split(".", 1)
    signature = base64.urlsafe_b64decode(signature_part + "=" * (-len(signature_part) % 4))
    expected = hmac.new(secret, payload_part.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
      return None
    payload = base64.urlsafe_b64decode(payload_part + "=" * (-len(payload_part) % 4))
    session = json.loads(payload)
    username = session["username"]
    role = session.get("role", "administrator")
    if (
      session["exp"] <= time.time()
      or not isinstance(username, str)
      or role not in {"administrator", "executive"}
    ):
      return None
    return username, role
  except (ValueError, KeyError, TypeError, json.JSONDecodeError):
    return None


def set_session_cookie(response: Response, username: str) -> None:
  response.set_cookie(
    SESSION_COOKIE,
    encode_session(username),
    max_age=SESSION_MAX_AGE,
    httponly=True,
    secure=os.environ.get("ADMIN_COOKIE_SECURE", "false").lower() == "true",
    samesite="strict",
    path="/",
  )


def current_user(request: Request) -> dict[str, Any]:
  token = request.cookies.get(SESSION_COOKIE, "")
  identity = decode_session_identity(token)
  if identity is None:
    raise HTTPException(status_code=401, detail="Sign-in required")
  username, role = identity
  table = "administrator" if role == "administrator" else "executive"
  id_column = "administrator_id" if role == "administrator" else "executive_id"
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute(
        f"SELECT {id_column}, username FROM core.{table} WHERE username = %s AND enabled",
        (username,),
      )
      account = cur.fetchone()
  if account is None:
    raise HTTPException(status_code=401, detail="Account is disabled or unavailable")
  return {"role": role, "username": account["username"], **account}


def current_admin(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
  if user["role"] != "administrator":
    raise HTTPException(status_code=403, detail="Administrator access required")
  return user


def validate_admin_credentials(username: str, password: str) -> None:
  if not username or len(username) > 80:
    raise HTTPException(status_code=400, detail="Username must be between 1 and 80 characters")
  if len(password) < 12 or len(password) > 1024:
    raise HTTPException(status_code=400, detail="Password must be between 12 and 1024 characters")


@app.get("/admin/session")
def admin_session(request: Request) -> dict[str, Any]:
  token = request.cookies.get(SESSION_COOKIE, "")
  identity = decode_session_identity(token) if token else None
  username = identity[0] if identity and identity[1] == "administrator" else None
  if username:
    with get_connection() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "SELECT administrator_id, username FROM core.administrator WHERE username = %s AND enabled",
          (username,),
        )
        admin = cur.fetchone()
    if admin:
      return {"administrator": admin, "setup_required": False}
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute("SELECT EXISTS (SELECT 1 FROM core.administrator WHERE enabled) AS has_admin")
      has_admin = cur.fetchone()["has_admin"]
  return {"administrator": None, "setup_required": not has_admin}


@app.get("/auth/session")
def auth_session(request: Request) -> dict[str, Any]:
  token = request.cookies.get(SESSION_COOKIE, "")
  identity = decode_session_identity(token) if token else None
  if identity:
    username, role = identity
    table = "administrator" if role == "administrator" else "executive"
    with get_connection() as conn:
      with conn.cursor() as cur:
        cur.execute(
          f"SELECT username FROM core.{table} WHERE username = %s AND enabled",
          (username,),
        )
        account = cur.fetchone()
    if account:
      return {"user": {"username": username, "role": role}, "setup_required": False}
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute("SELECT EXISTS (SELECT 1 FROM core.administrator) AS has_admin")
      has_admin = cur.fetchone()["has_admin"]
  return {"user": None, "setup_required": not has_admin}


LOGIN_PAGE = """
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Sign in | KRA Tax Intelligence</title>
    <style>
      :root { color-scheme: light; font-family: Arial, sans-serif; color: #18314f; background: #edf3f9; }
      * { box-sizing: border-box; }
      body { min-height: 100vh; display: grid; place-items: center; margin: 0; padding: 24px; }
      main { width: min(440px, 100%); padding: 34px; background: #fff; border: 1px solid #dfeaf5; border-radius: 16px; box-shadow: 0 16px 36px #0f4c811c; }
      h1 { margin: 0; color: #0a3557; font-size: 27px; }
      p { color: #58728a; line-height: 1.5; }
      form { display: grid; gap: 14px; margin-top: 24px; }
      label { display: grid; gap: 6px; color: #58728a; font-size: 13px; font-weight: 700; }
      input { width: 100%; padding: 11px 12px; border: 1px solid #bfd4ea; border-radius: 7px; font-size: 15px; }
      button { padding: 12px 16px; border: 0; border-radius: 7px; background: #0f4c81; color: white; font-size: 15px; font-weight: 700; cursor: pointer; }
      button:hover { background: #0a3557; }
      [role="alert"] { color: #b91c1c; font-size: 14px; }
      [hidden] { display: none !important; }
    </style>
  </head>
  <body>
    <main>
      <h1>KRA Tax Intelligence</h1>
      <p id="intro">Sign in with your administrator or executive account to access the internal dashboard.</p>
      <div id="service-error" role="alert" hidden></div>
      <form id="login-form" hidden>
        <label>Username<input name="username" autocomplete="username" maxlength="80" required></label>
        <label>Password<input name="password" type="password" autocomplete="current-password" required></label>
        <div id="login-error" role="alert" hidden></div>
        <button type="submit">Sign in</button>
      </form>
      <form id="setup-form" hidden>
        <label>One-time setup token<input name="setup_token" type="password" autocomplete="off" required></label>
        <label>Administrator username<input name="username" autocomplete="username" maxlength="80" required></label>
        <label>Administrator password<input name="password" type="password" autocomplete="new-password" minlength="12" maxlength="1024" required></label>
        <div id="setup-error" role="alert" hidden></div>
        <button type="submit">Set up first administrator</button>
      </form>
    </main>
    <script>
      const loginForm = document.getElementById('login-form');
      const setupForm = document.getElementById('setup-form');
      fetch('/auth/session').then(async (response) => {
        const session = await response.json();
        if (session.user) { window.location.replace('/'); return; }
        if (session.setup_required) {
          document.getElementById('intro').textContent = 'Create the first administrator account to secure and manage this dashboard.';
          setupForm.hidden = false;
        } else {
          loginForm.hidden = false;
        }
      }).catch(() => {
        const error = document.getElementById('service-error');
        error.textContent = 'Could not reach the service. Check your connection and try again.';
        error.hidden = false;
      });
      loginForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const error = document.getElementById('login-error');
        error.hidden = true;
        try {
          const response = await fetch('/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(Object.fromEntries(new FormData(loginForm)))
          });
          if (!response.ok) {
            error.textContent = response.status === 401 ? 'Invalid username or password.' : 'Sign-in failed. Try again.';
            error.hidden = false;
            return;
          }
          window.location.replace('/');
        } catch {
          error.textContent = 'Could not reach the service. Check your connection and try again.';
          error.hidden = false;
        }
      });
      setupForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const error = document.getElementById('setup-error');
        error.hidden = true;
        try {
          const response = await fetch('/admin/setup', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(Object.fromEntries(new FormData(setupForm)))
          });
          const result = await response.json();
          if (!response.ok) {
            error.textContent = result.detail || 'Administrator setup failed.';
            error.hidden = false;
            return;
          }
          setupForm.reset();
          setupForm.hidden = true;
          loginForm.hidden = false;
          document.getElementById('intro').textContent = 'Administrator created. Sign in to continue.';
        } catch {
          error.textContent = 'Could not reach the service or read its response. Try again.';
          error.hidden = false;
        }
      });
    </script>
  </body>
</html>
"""


@app.get("/login", response_class=HTMLResponse)
def login_page() -> str:
  return LOGIN_PAGE


@app.post("/admin/setup", status_code=201)
def setup_first_admin(payload: dict[str, str] = Body(...)) -> dict[str, str]:
  configured_token = os.environ.get("ADMIN_SETUP_TOKEN", "")
  if len(configured_token) < 32:
    raise HTTPException(status_code=503, detail="First-administrator setup is not configured")
  if not hmac.compare_digest(payload.get("setup_token", ""), configured_token):
    raise HTTPException(status_code=401, detail="Invalid setup token")
  username = payload.get("username", "").strip()
  password = payload.get("password", "")
  validate_admin_credentials(username, password)
  password_hash = hash_password(password)
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute("LOCK TABLE core.administrator IN EXCLUSIVE MODE")
      cur.execute("SELECT EXISTS (SELECT 1 FROM core.administrator) AS has_admin")
      if cur.fetchone()["has_admin"]:
        raise HTTPException(status_code=409, detail="Administrator setup has already been completed")
      cur.execute(
        "INSERT INTO core.administrator (username, password_hash) VALUES (%s, %s) RETURNING administrator_id",
        (username, password_hash),
      )
      administrator_id = cur.fetchone()["administrator_id"]
      cur.execute(
        """INSERT INTO audit.admin_change_log
           (administrator_id, action, entity_type, entity_id, new_values)
           VALUES (%s, 'administrator.bootstrap', 'administrator', %s, %s::jsonb)""",
        (administrator_id, username, json.dumps({"username": username})),
      )
  return {"username": username, "message": "Administrator created; sign in to continue"}


@app.post("/admin/login")
def admin_login(payload: dict[str, str] = Body(...), response: Response = None) -> dict[str, str]:
  username = payload.get("username", "").strip()
  password = payload.get("password", "")
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute(
        "SELECT password_hash FROM core.administrator WHERE username = %s AND enabled",
        (username,),
      )
      row = cur.fetchone()
  if row is None or not verify_password(password, row["password_hash"]):
    raise HTTPException(status_code=401, detail="Invalid username or password")
  if response is None:
    raise HTTPException(status_code=500, detail="Could not create administrator session")
  set_session_cookie(response, username)
  return {"username": username}


@app.post("/auth/login")
def user_login(payload: dict[str, str] = Body(...), response: Response = None) -> dict[str, str]:
  username = payload.get("username", "").strip()
  password = payload.get("password", "")
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute(
        """SELECT password_hash, 'administrator' AS role
           FROM core.administrator WHERE username = %s AND enabled
           UNION ALL
           SELECT password_hash, 'executive' AS role
           FROM core.executive WHERE username = %s AND enabled""",
        (username, username),
      )
      account = cur.fetchone()
  if account is None or not verify_password(password, account["password_hash"]):
    raise HTTPException(status_code=401, detail="Invalid username or password")
  if response is None:
    raise HTTPException(status_code=500, detail="Could not create user session")
  response.set_cookie(
    SESSION_COOKIE,
    encode_session(username, account["role"]),
    max_age=SESSION_MAX_AGE,
    httponly=True,
    secure=os.environ.get("ADMIN_COOKIE_SECURE", "false").lower() == "true",
    samesite="strict",
    path="/",
  )
  return {"username": username, "role": account["role"]}


@app.post("/auth/logout")
def user_logout(response: Response) -> dict[str, str]:
  response.delete_cookie(
    SESSION_COOKIE,
    path="/",
    secure=os.environ.get("ADMIN_COOKIE_SECURE", "false").lower() == "true",
    httponly=True,
    samesite="strict",
  )
  return {"message": "Signed out"}


@app.post("/admin/logout")
def admin_logout(response: Response) -> dict[str, str]:
  response.delete_cookie(
    SESSION_COOKIE,
    path="/",
    secure=os.environ.get("ADMIN_COOKIE_SECURE", "false").lower() == "true",
    httponly=True,
    samesite="strict",
  )
  return {"message": "Signed out"}


@app.post("/admin/administrators", status_code=201)
def create_admin(
  payload: dict[str, str] = Body(...),
  admin: dict[str, Any] = Depends(current_admin),
) -> dict[str, str]:
  username = payload.get("username", "").strip()
  password = payload.get("password", "")
  validate_admin_credentials(username, password)
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute("LOCK TABLE core.administrator IN EXCLUSIVE MODE")
      cur.execute(
        """SELECT EXISTS (
             SELECT 1 FROM core.administrator WHERE username = %s
             UNION ALL
             SELECT 1 FROM core.executive WHERE username = %s
           ) AS username_taken""",
        (username, username),
      )
      if cur.fetchone()["username_taken"]:
        raise HTTPException(status_code=409, detail="That username is already in use")
      cur.execute(
        "INSERT INTO core.administrator (username, password_hash) VALUES (%s, %s) RETURNING administrator_id",
        (username, hash_password(password)),
      )
      created = cur.fetchone()
      cur.execute(
        """INSERT INTO audit.admin_change_log
           (administrator_id, action, entity_type, entity_id, new_values)
           VALUES (%s, 'administrator.created', 'administrator', %s, %s::jsonb)""",
        (admin["administrator_id"], username, json.dumps({"username": username})),
      )
  return {"username": username, "administrator_id": str(created["administrator_id"])}


@app.post("/admin/executives", status_code=201)
def create_executive(
  payload: dict[str, str] = Body(...),
  admin: dict[str, Any] = Depends(current_admin),
) -> dict[str, str]:
  username = payload.get("username", "").strip()
  password = payload.get("password", "")
  validate_admin_credentials(username, password)
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute("LOCK TABLE core.administrator IN EXCLUSIVE MODE")
      cur.execute(
        """SELECT EXISTS (
             SELECT 1 FROM core.administrator WHERE username = %s
             UNION ALL
             SELECT 1 FROM core.executive WHERE username = %s
           ) AS username_taken""",
        (username, username),
      )
      if cur.fetchone()["username_taken"]:
        raise HTTPException(status_code=409, detail="That username is already in use")
      cur.execute(
        "INSERT INTO core.executive (username, password_hash) VALUES (%s, %s) RETURNING executive_id",
        (username, hash_password(password)),
      )
      created = cur.fetchone()
      cur.execute(
        """INSERT INTO audit.admin_change_log
           (administrator_id, action, entity_type, entity_id, new_values)
           VALUES (%s, 'executive.created', 'executive', %s, %s::jsonb)""",
        (admin["administrator_id"], username, json.dumps({"username": username})),
      )
  return {"username": username, "executive_id": str(created["executive_id"])}


@app.get("/admin/audit-log")
def get_admin_audit_log(
  admin: dict[str, Any] = Depends(current_admin), limit: int = 100
) -> list[dict[str, Any]]:
  bounded_limit = max(1, min(limit, 500))
  with get_connection() as conn:
    with conn.cursor() as cur:
      cur.execute(
        """SELECT l.log_id, a.username, l.action, l.entity_type, l.entity_id,
              l.old_values, l.new_values, l.changed_at
           FROM audit.admin_change_log l
           JOIN core.administrator a ON a.administrator_id = l.administrator_id
           ORDER BY l.changed_at DESC, l.log_id DESC LIMIT %s""",
        (bounded_limit,),
      )
      return cur.fetchall()


@app.get("/", response_class=HTMLResponse)
def dashboard_page(request: Request) -> str:
    identity = decode_session_identity(request.cookies.get(SESSION_COOKIE, ""))
    if identity is None:
        return LOGIN_PAGE
    try:
        current_user(request)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        return LOGIN_PAGE
    return """
    <html>
      <head>
        <title>KRA Tax Anomaly Dashboard</title>
        <style>
          :root {
            --kra-blue: #0f4c81;
            --kra-blue-dark: #0a3557;
            --kra-gold: #f5b700;
            --kra-gold-soft: #fff1b8;
            --kra-green: #1e7a5d;
            --kra-green-soft: #dff7ef;
            --kra-red: #c13d3d;
            --kra-red-soft: #fde6e6;
            --kra-slate: #17324a;
            --kra-bg: #edf3f9;
            --kra-card: #ffffff;
            --kra-text: #18314f;
            --kra-muted: #58728a;
          }
          body { font-family: Arial, sans-serif; margin: 0; background: linear-gradient(180deg, var(--kra-bg) 0%, #f7fafc 100%); color: var(--kra-text); }
          .page-shell { max-width: 1500px; margin: 0 auto; padding: 28px 22px 40px; visibility: hidden; }
          .page-shell.ready { visibility: visible; }
          .header-panel { background: linear-gradient(135deg, var(--kra-blue-dark) 0%, var(--kra-blue) 55%, var(--kra-gold) 160%); color: white; border-radius: 18px; padding: 28px 30px; margin-bottom: 22px; box-shadow: 0 16px 28px rgba(15, 76, 129, 0.22); }
          .admin-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; padding: 12px 0; margin: -12px 0 16px; border-bottom: 1px solid #d7e3ed; }
          .admin-state { color: var(--kra-muted); font-size: 13px; }
          .admin-actions { display: flex; gap: 8px; flex-wrap: wrap; }
          .audit-panel { margin: 0 0 20px; background: white; border: 1px solid #dfeaf5; border-radius: 8px; padding: 16px; }
          .audit-panel[hidden] { display: none; }
          #invoice-edit-dialog { width: min(560px, calc(100% - 32px)); border: 1px solid #bfd4ea; border-radius: 8px; padding: 20px; color: var(--kra-text); }
          #invoice-edit-dialog::backdrop { background: rgba(10, 35, 55, 0.55); }
          #invoice-edit-form { display: grid; gap: 12px; }
          #invoice-edit-form h2 { margin: 0; color: var(--kra-blue-dark); }
          #invoice-edit-form label { display: grid; gap: 5px; font-size: 12px; font-weight: 700; color: var(--kra-muted); }
          #invoice-edit-form input { width: 100%; box-sizing: border-box; border: 1px solid #bfd4ea; border-radius: 6px; padding: 8px 10px; font-size: 14px; color: var(--kra-text); }
          #case-review-dialog { width: min(480px, calc(100% - 32px)); border: 1px solid #bfd4ea; border-radius: 8px; padding: 20px; color: var(--kra-text); }
          #case-review-dialog::backdrop { background: rgba(10, 35, 55, 0.55); }
          #case-review-form { display: grid; gap: 12px; }
          #case-review-form h2 { margin: 0; color: var(--kra-blue-dark); }
          #case-review-form label { display: grid; gap: 5px; font-size: 12px; font-weight: 700; color: var(--kra-muted); }
          #case-review-form textarea { width: 100%; box-sizing: border-box; border: 1px solid #bfd4ea; border-radius: 6px; padding: 8px 10px; font: inherit; }
          .case-review-error { color: #b91c1c; font-size: 13px; }
          #account-create-dialog { width: min(440px, calc(100% - 32px)); border: 1px solid #bfd4ea; border-radius: 8px; padding: 20px; color: var(--kra-text); }
          #account-create-dialog::backdrop { background: rgba(10, 35, 55, 0.55); }
          #account-create-form { display: grid; gap: 12px; }
          #account-create-form h2 { margin: 0; color: var(--kra-blue-dark); }
          #account-create-form label { display: grid; gap: 5px; font-size: 12px; font-weight: 700; color: var(--kra-muted); }
          #account-create-form input { width: 100%; box-sizing: border-box; border: 1px solid #bfd4ea; border-radius: 6px; padding: 8px 10px; font-size: 14px; color: var(--kra-text); }
          #account-create-error { color: #b91c1c; font-size: 13px; }
          .invoice-table { min-width: 980px; }
          h1 { margin: 0; font-size: 40px; letter-spacing: -0.04em; }
          .subtitle { margin-top: 10px; color: #e9f4ff; font-size: 15px; }
          .summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 16px; margin: 18px 0 24px; }
          .metric { background: linear-gradient(180deg, #ffffff 0%, #f8fbff 100%); border-radius: 16px; padding: 18px 18px 16px; box-shadow: 0 6px 18px rgba(15, 76, 129, 0.08); border-left: 6px solid #d9e5ef; }
          .metric:nth-child(1) { border-left-color: var(--kra-blue); }
          .metric:nth-child(2) { border-left-color: var(--kra-green); }
          .metric:nth-child(3) { border-left-color: var(--kra-gold); }
          .metric:nth-child(4) { border-left-color: var(--kra-red); }
          .metric-label { display: block; font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--kra-muted); }
          .metric-value { display: block; font-size: 30px; font-weight: 800; margin-top: 10px; line-height: 1.1; }
          .metric-note { display: block; color: var(--kra-muted); font-size: 12px; margin-top: 4px; }
          .priority-panel { margin: 0 0 22px; background: white; border-radius: 18px; box-shadow: 0 8px 20px rgba(15, 76, 129, 0.08); border: 1px solid #dfeaf5; padding: 18px 20px; }
          .priority-header { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
          .priority-title { font-size: 18px; font-weight: 800; color: var(--kra-blue-dark); }
          .priority-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
          .priority-item { border: 1px solid #dfeaf5; border-radius: 12px; background: linear-gradient(180deg, #ffffff 0%, #f8fbfe 100%); padding: 14px 14px 12px; }
          .priority-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
          .priority-taxpayer { font-weight: 800; color: var(--kra-blue-dark); }
          .priority-risk { font-size: 12px; font-weight: 800; color: #0f172a; }
          .priority-type { margin-top: 8px; font-size: 13px; color: var(--kra-muted); }
          .toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 8px 0 18px; flex-wrap: wrap; }
          .legend { display: flex; gap: 10px; flex-wrap: wrap; }
          .legend-item { display: inline-flex; align-items: center; gap: 8px; font-size: 12px; color: #475569; }
          .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
          .filter-buttons { display: flex; gap: 8px; flex-wrap: wrap; }
          .filter-btn { border: 1px solid #bfd4ea; background: white; border-radius: 999px; padding: 7px 14px; font-size: 12px; font-weight: 700; color: var(--kra-slate); cursor: pointer; box-shadow: 0 1px 2px rgba(15, 76, 129, 0.08); }
          .filter-btn.active { background: var(--kra-blue); color: white; border-color: var(--kra-blue); }
          .action-btn { border: 1px solid var(--kra-gold); background: linear-gradient(180deg, #fff8dd 0%, #fff0b3 100%); border-radius: 999px; padding: 8px 14px; font-size: 12px; font-weight: 800; color: var(--kra-blue-dark); cursor: pointer; box-shadow: 0 2px 8px rgba(245, 183, 0, 0.2); }
          .risk-pill { display: inline-flex; min-width: 86px; align-items: center; justify-content: center; border-radius: 999px; padding: 6px 10px; font-size: 12px; font-weight: 800; }
          .detail-panel { margin: 0 0 18px; background: linear-gradient(180deg, #ffffff 0%, #f8fafc 100%); border: 1px solid #dfe7f1; border-radius: 16px; padding: 18px; box-shadow: 0 6px 18px rgba(15, 23, 42, 0.06); }
          .detail-panel.hidden { display: none; }
          .detail-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; flex-wrap: wrap; }
          .detail-title { font-size: 18px; font-weight: 800; }
          .detail-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-top: 12px; }
          .detail-item { background: white; border: 1px solid #edf2f7; border-radius: 12px; padding: 10px 12px; }
          .detail-label { display: block; font-size: 11px; text-transform: uppercase; letter-spacing: 0.07em; color: #64748b; }
          .detail-value { display: block; margin-top: 6px; font-size: 18px; font-weight: 700; }
          .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(500px, 1fr)); gap: 20px; }
          .card { background: white; border-radius: 18px; padding: 18px 18px 12px; box-shadow: 0 10px 24px rgba(15, 76, 129, 0.08); overflow: visible; }
          .card.full-width { grid-column: 1 / -1; }
          .card h2 { margin: 0 0 8px; font-size: 20px; color: var(--kra-blue-dark); }
          .executive-panel { display: none; background: linear-gradient(180deg, #fefdf7 0%, #fffaf0 100%); border: 1px solid #f2d57d; border-radius: 18px; padding: 20px; margin: 0 0 20px; box-shadow: 0 8px 20px rgba(245, 183, 0, 0.08); }
          .executive-mode .executive-panel { display: block; }
          .executive-mode .grid { display: none; }
          .executive-access #priority-panel,
          .executive-access #detail-panel,
          .executive-access .search-panel,
          .executive-access .toolbar,
          .executive-access .grid { display: none; }
          .executive-access #executive-panel { display: block; }
          .executive-access #summary { display: none; }
          .exec-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
          .exec-item { background: #fff; border: 1px solid #f2d57d; border-radius: 12px; padding: 12px 14px; }
          .exec-item strong { display: block; color: var(--kra-blue-dark); margin-bottom: 6px; }
          table { width: 100%; border-collapse: separate; border-spacing: 0; margin-top: 8px; table-layout: auto; }
          th, td { border-bottom: 1px solid #e2e8f0; text-align: left; padding: 14px 10px; vertical-align: middle; white-space: normal; word-break: break-word; overflow-wrap: anywhere; font-size: 15px; line-height: 1.45; }
          th { font-size: 11px; text-transform: uppercase; letter-spacing: 0.07em; color: #64748b; background: #f8fafc; }
          tbody tr { min-height: 60px; }
          tbody tr:nth-child(even) { background: #f8fafc; }
          tbody tr:hover { background: #eff6ff; }
          .status { font-weight: 700; display: inline-flex; align-items: center; justify-content: center; padding: 6px 10px; border-radius: 999px; white-space: nowrap; min-width: 100px; }
          .matched { background: rgba(22, 163, 74, 0.12); color: #166534; }
          .warning { background: rgba(245, 158, 11, 0.12); color: #b45309; }
          .alert { background: rgba(220, 38, 38, 0.12); color: #b91c1c; }
          .finding-label { display: inline-block; line-height: 1.4; }
          .muted { color: #64748b; }
          .review-btn { border: 1px solid #bfd4ea; background: white; border-radius: 8px; padding: 7px 10px; font-size: 12px; font-weight: 700; color: var(--kra-blue-dark); cursor: pointer; }
          .review-btn:hover { background: #eff6ff; }
          .search-panel { margin: 0 0 22px; background: white; border-radius: 18px; padding: 18px 20px; box-shadow: 0 8px 20px rgba(15, 76, 129, 0.08); border: 1px solid #dfeaf5; }
          .search-form { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
          .search-input { flex: 1 1 320px; min-width: 220px; border: 1px solid #bfd4ea; border-radius: 8px; padding: 10px 12px; color: var(--kra-text); font-size: 14px; }
          .search-input:focus { outline: 3px solid rgba(15, 76, 129, 0.14); border-color: var(--kra-blue); }
          .search-results { overflow-x: auto; margin-top: 14px; }
          .search-results table { min-width: 820px; }
          .risk-table { min-width: 820px; table-layout: fixed; }
          .risk-table th { white-space: nowrap; }
          .risk-table th:nth-child(1) { width: 9%; }
          .risk-table th:nth-child(2) { width: 12%; }
          .risk-table th:nth-child(3) { width: 14%; }
          .risk-table th:nth-child(4) { width: 38%; }
          .risk-table th:nth-child(5) { width: 12%; }
          .risk-table th:nth-child(6) { width: 15%; }
          .risk-table td:nth-child(4) { min-width: 280px; }
          .risk-table .status, .risk-table .risk-pill, .risk-table .review-btn { white-space: nowrap; }
          @media (max-width: 1100px) {
            .grid { grid-template-columns: 1fr; }
            .card { overflow-x: auto; }
          }
        </style>
      </head>
      <body>
        <div class="page-shell">
          <div class="header-panel">
            <h1 id="dashboard-title">KRA Tax Anomaly Dashboard</h1>
            <div class="subtitle" id="dashboard-subtitle">Operational review of reconciliation, risk results, duplicate invoices, and case decisions.</div>
          </div>

          <div class="admin-bar">
            <div id="admin-state" class="admin-state">Checking administrator session...</div>
            <div id="admin-actions" class="admin-actions"></div>
          </div>

          <section id="audit-panel" class="audit-panel" hidden>
            <div class="priority-header">
              <div class="priority-title">Administrator change history</div>
              <button class="review-btn" id="close-audit-log" type="button" aria-label="Close administrator history">Close</button>
            </div>
            <div class="search-results" id="audit-log-results"></div>
          </section>

          <dialog id="invoice-edit-dialog">
            <form id="invoice-edit-form">
              <h2>Edit invoice</h2>
              <input type="hidden" name="invoice_id">
              <label>Invoice number<input name="invoice_number" required></label>
              <label>Seller taxpayer ID<input name="seller_taxpayer_id" type="number" min="1" required></label>
              <label>Buyer taxpayer ID<input name="buyer_taxpayer_id" type="number" min="1" required></label>
              <label>Invoice date<input name="invoice_date" type="date" required></label>
              <label>Taxable amount<input name="taxable_amount" type="number" min="0" step="0.01" required></label>
              <label>Output VAT<input name="output_vat" type="number" min="0" step="0.01" required></label>
              <label>Item description<input name="item_description" required></label>
              <div class="admin-actions">
                <button class="review-btn" type="button" id="cancel-invoice-edit">Cancel</button>
                <button class="action-btn" type="submit">Save invoice</button>
              </div>
            </form>
          </dialog>

          <dialog id="case-review-dialog">
            <form id="case-review-form">
              <h2 id="case-review-title">Update case review</h2>
              <input type="hidden" name="taxpayer_id">
              <input type="hidden" name="review_status">
              <label>Reviewer comments<textarea name="reviewer_comments" rows="4" maxlength="4000" placeholder="Optional notes about this review"></textarea></label>
              <div class="case-review-error" id="case-review-error" role="alert" hidden></div>
              <div class="admin-actions">
                <button class="review-btn" type="button" id="cancel-case-review">Cancel</button>
                <button class="action-btn" type="submit" id="save-case-review">Save review</button>
              </div>
            </form>
          </dialog>

          <dialog id="account-create-dialog">
            <form id="account-create-form">
              <h2 id="account-create-title">Create account</h2>
              <label>Username<input name="username" autocomplete="off" maxlength="80" required></label>
              <label>Initial password<input name="password" type="password" autocomplete="new-password" minlength="12" maxlength="1024" required></label>
              <div id="account-create-error" role="alert" hidden></div>
              <div class="admin-actions">
                <button class="review-btn" type="button" id="cancel-account-create">Cancel</button>
                <button class="action-btn" type="submit" id="save-account-create">Create account</button>
              </div>
            </form>
          </dialog>

          <div id="summary" class="summary"></div>

          <div class="search-panel">
            <div class="priority-header">
              <div class="priority-title">Taxpayer search</div>
              <div class="muted">Review sales, risk, and case status together</div>
            </div>
            <form id="taxpayer-search-form" class="search-form">
              <input id="taxpayer-search-input" class="search-input" type="search" placeholder="Search by PIN or business name" aria-label="Search by PIN or business name">
              <button class="action-btn" type="submit">Search</button>
            </form>
            <div id="taxpayer-search-results" class="search-results" hidden></div>
          </div>

          <div id="priority-panel" class="priority-panel">
            <div class="priority-header">
              <div class="priority-title">Top risk items</div>
              <div class="muted">Highest priority review list</div>
            </div>
            <div id="priority-list" class="priority-list"></div>
          </div>

          <div id="detail-panel" class="detail-panel hidden">
            <div class="detail-header">
              <div class="detail-title" id="detail-title">Selected issue</div>
              <div id="detail-severity" class="status matched">Low</div>
            </div>
            <div class="detail-grid" id="detail-grid"></div>
          </div>

          <div class="toolbar">
            <div class="legend">
              <span class="legend-item"><span class="dot" style="background:#1e7a5d"></span> Matched</span>
              <span class="legend-item"><span class="dot" style="background:#f5b700"></span> Warning</span>
              <span class="legend-item"><span class="dot" style="background:#c13d3d"></span> Critical</span>
            </div>
            <div class="filter-buttons">
              <button class="filter-btn" data-filter="all">All</button>
              <button class="filter-btn active" data-filter="anomaly">Anomalies only</button>
              <button class="filter-btn" data-filter="matched">Matched only</button>
              <button class="action-btn" id="executive-toggle">Executive view</button>
              <button class="action-btn" id="print-report">Print report</button>
            </div>
          </div>

          <div id="executive-panel" class="executive-panel">
            <div class="priority-header">
              <div>
                <div class="priority-title">Executive overview</div>
                <div class="muted">Portfolio-level indicators; taxpayer and invoice details are restricted.</div>
              </div>
              <button class="review-btn" id="executive-print" type="button">Print overview</button>
            </div>
            <div id="executive-summary-grid" class="exec-grid"></div>
          </div>

          <div class="grid">
            <div class="card full-width">
              <h2>eTIMS invoices</h2>
              <table class="invoice-table">
                <thead><tr><th>Invoice</th><th>Seller</th><th>Buyer</th><th>Date</th><th>Taxable amount</th><th>Output VAT</th><th>Description</th><th>Action</th></tr></thead>
                <tbody id="invoices-body"></tbody>
              </table>
            </div>
            <div class="card full-width">
              <h2>Reconciliation findings</h2>
              <table data-table-key="findings">
                <thead>
                  <tr>
                    <th data-sort-key="taxpayer_id">Taxpayer</th>
                    <th data-sort-key="event_date">Date</th>
                    <th data-sort-key="finding_type">Finding</th>
                    <th data-sort-key="risk_score">Risk</th>
                    <th data-sort-key="etims_taxable_amount">ETIMS</th>
                    <th data-sort-key="customs_value">Customs</th>
                    <th data-sort-key="variance">Variance</th>
                  </tr>
                </thead>
                <tbody id="findings-body"></tbody>
              </table>
            </div>
            <div class="card full-width">
              <h2>Risk results and case review</h2>
              <table class="risk-table" data-table-key="risk">
                <thead>
                  <tr>
                    <th data-sort-key="taxpayer_id">Taxpayer</th>
                    <th data-sort-key="risk_score">Score</th>
                    <th data-sort-key="risk_level">Level</th>
                    <th>Reason</th>
                    <th data-sort-key="review_status">Review</th>
                    <th>Action</th>
                  </tr>
                </thead>
                <tbody id="risk-body"></tbody>
              </table>
            </div>
            <div class="card">
              <h2>Duplicate invoice numbers</h2>
              <table data-table-key="duplicates">
                <thead>
                  <tr>
                    <th data-sort-key="invoice_number">Invoice</th>
                    <th data-sort-key="occurrence_count">Occurrences</th>
                    <th data-sort-key="buyer_taxpayer_ids">Buyers</th>
                  </tr>
                </thead>
                <tbody id="duplicates-body"></tbody>
              </table>
            </div>
            <div class="card">
              <h2>Invoice timing gaps</h2>
              <table data-table-key="gaps">
                <thead>
                  <tr>
                    <th data-sort-key="buyer_taxpayer_id">Buyer</th>
                    <th data-sort-key="invoice_number">Invoice</th>
                    <th data-sort-key="invoice_date">Invoice date</th>
                    <th data-sort-key="previous_invoice_date">Prev date</th>
                    <th data-sort-key="days_since_previous_invoice">Days gap</th>
                  </tr>
                </thead>
                <tbody id="gaps-body"></tbody>
              </table>
            </div>
          </div>
        </div>

        <script>
          let signedInAdmin = null;

          function escapeHTML(value) {
            return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
          }

          function openCaseReview(taxpayerId, status, comments) {
            const form = document.getElementById('case-review-form');
            form.elements.namedItem('taxpayer_id').value = taxpayerId;
            form.elements.namedItem('review_status').value = status;
            form.elements.namedItem('reviewer_comments').value = comments || '';
            document.getElementById('case-review-title').textContent =
              status === 'reviewed' ? 'Mark case as reviewed' : 'Reopen case review';
            document.getElementById('case-review-error').hidden = true;
            document.getElementById('case-review-dialog').showModal();
          }

          async function refreshAdminSession() {
            const response = await fetch('/auth/session');
            const session = await response.json();
            signedInAdmin = session.user?.role === 'administrator';
            const state = document.getElementById('admin-state');
            const actions = document.getElementById('admin-actions');
            if (session.user) {
              const roleName = signedInAdmin ? 'Administrator' : 'Executive (read-only)';
              state.textContent = `Signed in as ${session.user.username} · ${roleName}`;
              actions.innerHTML = signedInAdmin
                ? '<button class="review-btn" id="show-audit-log" type="button">Change history</button><button class="review-btn" id="add-admin" type="button">Add administrator</button><button class="review-btn" id="add-executive" type="button">Add executive</button><button class="review-btn" id="admin-logout" type="button">Sign out</button>'
                : '<button class="review-btn" id="admin-logout" type="button">Sign out</button>';
              if (signedInAdmin) {
                document.getElementById('show-audit-log').addEventListener('click', loadAuditLog);
                document.getElementById('add-admin').addEventListener('click', () => openAccountCreateDialog('administrator'));
                document.getElementById('add-executive').addEventListener('click', () => openAccountCreateDialog('executive'));
              }
              document.getElementById('admin-logout').addEventListener('click', signOutAdmin);
              document.querySelector('.page-shell').classList.add('ready');
            }
            return session.user;
          }

          function openAccountCreateDialog(role) {
            const form = document.getElementById('account-create-form');
            form.dataset.role = role;
            form.reset();
            const accountType = role === 'executive' ? 'executive' : 'administrator';
            document.getElementById('account-create-title').textContent = `Add ${accountType}`;
            document.getElementById('save-account-create').textContent = `Create ${accountType}`;
            document.getElementById('account-create-error').hidden = true;
            document.getElementById('account-create-dialog').showModal();
            form.elements.namedItem('username').focus();
          }

          document.getElementById('cancel-account-create').addEventListener('click', () => {
            document.getElementById('account-create-dialog').close();
          });

          document.getElementById('account-create-form').addEventListener('submit', async (event) => {
            event.preventDefault();
            const form = event.currentTarget;
            const error = document.getElementById('account-create-error');
            const accountType = form.dataset.role === 'executive' ? 'executive' : 'administrator';
            error.hidden = true;
            const saveButton = document.getElementById('save-account-create');
            saveButton.disabled = true;
            try {
              const response = await fetch(`/admin/${accountType === 'executive' ? 'executives' : 'administrators'}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(Object.fromEntries(new FormData(form)))
              });
              const result = await response.json();
              if (!response.ok) {
                error.textContent = result.detail || `${accountType} account could not be created.`;
                error.hidden = false;
                return;
              }
              document.getElementById('account-create-dialog').close();
              form.reset();
              window.alert(`${accountType[0].toUpperCase()}${accountType.slice(1)} account created. Share the initial password securely.`);
            } catch {
              error.textContent = 'Could not reach the service. Check your connection and try again.';
              error.hidden = false;
            } finally {
              saveButton.disabled = false;
            }
          });

          async function signOutAdmin() {
            await fetch('/auth/logout', { method: 'POST' });
            document.getElementById('audit-panel').hidden = true;
            window.location.replace('/login');
          }

          async function loadAuditLog() {
            const response = await fetch('/admin/audit-log');
            if (!response.ok) { window.alert('Administrator history could not be loaded.'); return; }
            const entries = await response.json();
            const container = document.getElementById('audit-log-results');
            container.innerHTML = entries.length ? `<table><thead><tr><th>When</th><th>Administrator</th><th>Action</th><th>Record</th><th>Fields changed</th><th>Before</th><th>After</th></tr></thead><tbody>${entries.map((entry) => `<tr><td>${escapeHTML(new Date(entry.changed_at).toLocaleString())}</td><td>${escapeHTML(entry.username)}</td><td>${escapeHTML(entry.action)}</td><td>${escapeHTML(`${entry.entity_type} ${entry.entity_id}`)}</td><td>${escapeHTML(Object.keys(entry.new_values ?? {}).join(', '))}</td><td>${escapeHTML(JSON.stringify(entry.old_values ?? {}))}</td><td>${escapeHTML(JSON.stringify(entry.new_values ?? {}))}</td></tr>`).join('')}</tbody></table>` : '<div class="muted">No administrator changes have been recorded.</div>';
            document.getElementById('audit-panel').hidden = false;
          }

          async function loadInvoices() {
            const response = await fetch('/invoices');
            if (!response.ok) return;
            const rows = await response.json();
            const tbody = document.getElementById('invoices-body');
            tbody.innerHTML = rows.length ? rows.map((invoice) => `
              <tr>
                <td>${escapeHTML(invoice.invoice_number)}</td>
                <td>${escapeHTML(invoice.seller_taxpayer_id)}</td>
                <td>${escapeHTML(invoice.buyer_taxpayer_id)}</td>
                <td>${escapeHTML(invoice.invoice_date)}</td>
                <td>${formatMoney(invoice.taxable_amount)}</td>
                <td>${formatMoney(invoice.output_vat)}</td>
                <td>${escapeHTML(invoice.item_description)}</td>
                <td><button class="review-btn invoice-edit" data-invoice='${escapeHTML(JSON.stringify(invoice))}' ${signedInAdmin ? '' : 'disabled title="Sign in as an administrator to edit invoices"'}>Edit</button></td>
              </tr>`).join('') : '<tr><td colspan="8">No invoices found</td></tr>';
            tbody.querySelectorAll('.invoice-edit').forEach((button) => button.addEventListener('click', () => {
              const invoice = JSON.parse(button.dataset.invoice);
              const form = document.getElementById('invoice-edit-form');
              for (const [key, value] of Object.entries(invoice)) {
                const field = form.elements.namedItem(key);
                if (field) field.value = value;
              }
              document.getElementById('invoice-edit-dialog').showModal();
            }));
          }

          async function loadFindings(initialLoad = false) {
            const response = await fetch('/findings');
            if (!response.ok) return;
            const rows = (await response.json()).map((row) => ({ ...row, risk_score: computeRiskScore(row) }));
            renderPriorityList(rows);
            renderExecutiveSummary(rows);
            const activeFilter = document.querySelector('.filter-btn.active')?.dataset.filter || 'anomaly';
            renderFindingsTable(rows, sortState.findings.key, sortState.findings.direction, activeFilter);
            if (initialLoad) {
              attachSortHandlers('findings', rows, (data, key, direction) => renderFindingsTable(
                data,
                key,
                direction,
                document.querySelector('.filter-btn.active')?.dataset.filter || 'anomaly',
              ));
            }
          }

          document.getElementById('cancel-invoice-edit').addEventListener('click', () => {
            document.getElementById('invoice-edit-dialog').close();
          });

          document.getElementById('invoice-edit-form').addEventListener('submit', async (event) => {
            event.preventDefault();
            if (!signedInAdmin) return;
            const form = event.currentTarget;
            const invoiceId = form.elements.namedItem('invoice_id').value;
            const payload = Object.fromEntries(new FormData(form));
            delete payload.invoice_id;
            payload.seller_taxpayer_id = Number(payload.seller_taxpayer_id);
            payload.buyer_taxpayer_id = Number(payload.buyer_taxpayer_id);
            payload.taxable_amount = Number(payload.taxable_amount);
            payload.output_vat = Number(payload.output_vat);
            const response = await fetch(`/invoices/${invoiceId}`, {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(payload)
            });
            if (!response.ok) {
              const error = await response.json();
              window.alert(`Invoice could not be saved: ${error.detail || 'Unexpected error'}`);
              return;
            }
            document.getElementById('invoice-edit-dialog').close();
            await Promise.all([loadInvoices(), loadFindings(), loadSummary(), loadRiskResults()]);
            renderGenericTable('duplicates', '/duplicate-invoices', formatDuplicate, 3);
            renderGenericTable('gaps', '/timing-gaps', formatGap, 5);
            if (!document.getElementById('audit-panel').hidden) await loadAuditLog();
          });

          document.addEventListener('click', (event) => {
            if (event.target.id === 'close-audit-log') document.getElementById('audit-panel').hidden = true;
          });

          const sortState = {
            findings: { key: 'risk_score', direction: 'desc' },
            risk: { key: 'risk_score', direction: 'desc' },
            duplicates: { key: 'occurrence_count', direction: 'desc' },
            gaps: { key: 'days_since_previous_invoice', direction: 'desc' }
          };

          function computeRiskScore(row) {
            const base = row.finding_type === 'matched' ? 0 : row.finding_type === 'amount_mismatch' ? 68 : 86;
            const amountSpread = Math.abs(Number(row.etims_taxable_amount || 0) - Number(row.customs_value || 0));
            const varianceBoost = Math.min(18, amountSpread / 1000000);
            return Math.round(base + varianceBoost);
          }

          function getSeverity(type) {
            if (type === 'matched') return { label: 'Low', cls: 'matched' };
            if (type === 'amount_mismatch') return { label: 'Medium', cls: 'warning' };
            return { label: 'High', cls: 'alert' };
          }

          function formatMoney(value) {
            const num = Number(value || 0);
            return num.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
          }

          function renderTaxpayerSearch(rows) {
            const container = document.getElementById('taxpayer-search-results');
            container.hidden = false;
            if (!rows.length) {
              container.innerHTML = '<div class="muted">No taxpayers matched that search.</div>';
              return;
            }

            container.innerHTML = `
              <table>
                <thead><tr><th>PIN</th><th>Business</th><th>Recorded sales</th><th>Declared sales</th><th>Variance</th><th>Risk</th><th>Review</th></tr></thead>
                <tbody>${rows.map((row) => `
                  <tr>
                    <td>${row.kra_pin}</td>
                    <td>${row.legal_name}</td>
                    <td>${formatMoney(row.recorded_sales)}</td>
                    <td>${formatMoney(row.declared_sales)}</td>
                    <td>${formatMoney(row.sales_variance)}</td>
                    <td><span class="risk-pill ${riskClass(row.risk_level)}">${row.risk_score}/100</span></td>
                    <td>${row.review_status}</td>
                  </tr>
                `).join('')}</tbody>
              </table>
            `;
          }

          function bindTaxpayerSearch() {
            document.getElementById('taxpayer-search-form').addEventListener('submit', async (event) => {
              event.preventDefault();
              const query = document.getElementById('taxpayer-search-input').value.trim();
              const response = await fetch(`/taxpayers/search?q=${encodeURIComponent(query)}`);
              if (!response.ok) {
                renderTaxpayerSearch([]);
                return;
              }
              renderTaxpayerSearch(await response.json());
            });
          }

          function renderPriorityList(rows) {
            const panel = document.getElementById('priority-list');
            const anomalies = rows.filter((row) => row.finding_type !== 'matched').slice().sort((a, b) => computeRiskScore(b) - computeRiskScore(a)).slice(0, 5);

            if (!anomalies.length) {
              panel.innerHTML = '<div class="priority-item"><div class="priority-type">No anomalies in the current filter.</div></div>';
              return;
            }

            panel.innerHTML = anomalies.map((row) => {
              const info = getSeverity(row.finding_type || 'matched');
              return `
                <div class="priority-item">
                  <div class="priority-row">
                    <div class="priority-taxpayer">${row.taxpayer_id}</div>
                    <span class="status ${info.cls} priority-risk">${computeRiskScore(row)}/100</span>
                  </div>
                  <div class="priority-type">${row.finding_type}</div>
                  <div class="muted" style="margin-top: 8px;">${row.event_date} · ${formatMoney(Math.abs(Number(row.etims_taxable_amount || 0) - Number(row.customs_value || 0)))}</div>
                </div>
              `;
            }).join('');
          }

          function renderExecutiveSummary(summary) {
            const container = document.getElementById('executive-summary-grid');
            const metrics = [
              ['Taxpayers monitored', summary.total_taxpayers],
              ['Flagged taxpayers', summary.flagged_taxpayers],
              ['Open anomalies', summary.anomaly_findings],
              ['Reconciled findings', summary.matched_findings],
              ['Aggregate sales variance', formatMoney(summary.total_sales_variance)],
              ['Duplicate invoice groups', summary.total_duplicates],
              ['Invoice timing gaps', summary.total_timing_gaps]
            ];

            container.innerHTML = metrics.map(([label, value]) => `
              <div class="exec-item">
                <strong>${escapeHTML(label)}</strong>
                <div>${escapeHTML(value)}</div>
              </div>
            `).join('');
          }

          function showDetail(row) {
            const panel = document.getElementById('detail-panel');
            const grid = document.getElementById('detail-grid');
            const title = document.getElementById('detail-title');
            const severity = document.getElementById('detail-severity');
            const info = getSeverity(row.finding_type || 'matched');

            title.textContent = `${row.taxpayer_id || row.buyer_taxpayer_id || 'Record'} — ${row.finding_type || 'Record detail'}`;
            severity.textContent = info.label;
            severity.className = `status ${info.cls}`;

            const fields = [
              ['Taxpayer', row.taxpayer_id ?? row.buyer_taxpayer_id ?? '-'],
              ['Date', row.event_date ?? row.invoice_date ?? row.previous_invoice_date ?? '-'],
              ['Finding', row.finding_type ?? 'Record detail'],
              ['Risk score', `${computeRiskScore(row)}/100`],
              ['ETIMS', formatMoney(row.etims_taxable_amount ?? 0)],
              ['Customs', formatMoney(row.customs_value ?? 0)],
              ['Variance', formatMoney(Math.abs(Number(row.etims_taxable_amount || 0) - Number(row.customs_value || 0)))],
              ['Invoice', row.invoice_number ?? '-'],
              ['Occurrences', row.occurrence_count ?? '-'],
              ['Buyers', Array.isArray(row.buyer_taxpayer_ids) ? row.buyer_taxpayer_ids.join(', ') : (row.buyer_taxpayer_ids ?? '-')],
              ['Days gap', row.days_since_previous_invoice ?? '-']
            ];

            grid.innerHTML = fields
              .filter(([, value]) => value !== '-'
                || (Array.isArray(value) && value.length > 0))
              .map(([label, value]) => `
                <div class="detail-item">
                  <span class="detail-label">${label}</span>
                  <span class="detail-value">${value}</span>
                </div>
              `)
              .join('');

            panel.classList.remove('hidden');
          }

          async function loadSummary() {
            const res = await fetch('/summary');
            if (!res.ok) throw new Error('Dashboard summary could not be loaded');
            const summary = await res.json();
            renderExecutiveSummary(summary);
            if (!signedInAdmin) return;
            const el = document.getElementById('summary');
            el.innerHTML = `
              <div class="metric">
                <span class="metric-label">Taxpayers analysed</span>
                <span class="metric-value">${summary.total_taxpayers}</span>
                <span class="metric-note">Synthetic review population</span>
              </div>
              <div class="metric">
                <span class="metric-label">Flagged taxpayers</span>
                <span class="metric-value">${summary.flagged_taxpayers}</span>
                <span class="metric-note">Require prioritisation</span>
              </div>
              <div class="metric">
                <span class="metric-label">Sales variance</span>
                <span class="metric-value">${formatMoney(summary.total_sales_variance)}</span>
                <span class="metric-note">Recorded versus declared</span>
              </div>
              <div class="metric">
                <span class="metric-label">Total findings</span>
                <span class="metric-value">${summary.total_findings}</span>
                <span class="metric-note">${summary.anomaly_findings} operational issues</span>
              </div>
              <div class="metric">
                <span class="metric-label">Matched</span>
                <span class="metric-value">${summary.matched_findings}</span>
                <span class="metric-note">Fully reconciled records</span>
              </div>
              <div class="metric">
                <span class="metric-label">Duplicates</span>
                <span class="metric-value">${summary.total_duplicates}</span>
                <span class="metric-note">Repeat invoice numbers</span>
              </div>
              <div class="metric">
                <span class="metric-label">Timing gaps</span>
                <span class="metric-value">${summary.total_timing_gaps}</span>
                <span class="metric-note">More than 30 days apart</span>
              </div>
            `;
          }

          function riskClass(level) {
            if (level === 'high') return 'alert';
            if (level === 'medium') return 'warning';
            return 'matched';
          }

          function renderRiskResults(rows, key = sortState.risk.key, direction = sortState.risk.direction) {
            const tbody = document.getElementById('risk-body');
            if (!tbody) return;

            const sorted = sortRows(rows, key, direction);
            tbody.innerHTML = sorted.length ? sorted.map((row) => `
              <tr>
                <td>${row.taxpayer_id}</td>
                <td><span class="risk-pill ${riskClass(row.risk_level)}">${row.risk_score}/100</span></td>
                <td class="status ${riskClass(row.risk_level)}">${row.risk_level}</td>
                <td>${row.reason}</td>
                <td>${row.review_status}</td>
                    <td><button class="review-btn" data-taxpayer-id="${row.taxpayer_id}" data-status="${row.review_status}" ${signedInAdmin ? '' : 'disabled title="Sign in as an administrator to update reviews"'}>${row.review_status === 'reviewed' ? 'Reopen' : 'Mark reviewed'}</button></td>
              </tr>
            `).join('') : '<tr><td colspan="6">No risk results</td></tr>';

            tbody.querySelectorAll('.review-btn').forEach((button) => {
              button.addEventListener('click', async () => {
                const taxpayerId = button.dataset.taxpayerId;
                const reviewed = button.dataset.status !== 'reviewed';
                  const row = sorted.find((result) => String(result.taxpayer_id) === taxpayerId);
                  openCaseReview(
                    taxpayerId,
                    reviewed ? 'reviewed' : 'pending',
                    row?.reviewer_comments || ''
                  );
              });
            });
          }

          document.getElementById('cancel-case-review').addEventListener('click', () => {
            document.getElementById('case-review-dialog').close();
          });

          document.getElementById('case-review-form').addEventListener('submit', async (event) => {
            event.preventDefault();
            const form = event.currentTarget;
            const values = Object.fromEntries(new FormData(form));
            const error = document.getElementById('case-review-error');
            const saveButton = document.getElementById('save-case-review');
            saveButton.disabled = true;
            error.hidden = true;
            try {
              const response = await fetch(`/case-reviews/${values.taxpayer_id}`, {
                  method: 'PATCH',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    review_status: values.review_status,
                    reviewer_comments: values.reviewer_comments
                  })
              });
              let result;
              try {
                  result = await response.json();
              } catch {
                  error.textContent = `The service returned an unexpected response (${response.status}).`;
                  error.hidden = false;
                  return;
              }
              if (!response.ok) {
                  error.textContent = result.detail || `The case review could not be saved (${response.status}).`;
                  error.hidden = false;
                  return;
              }
              document.getElementById('case-review-dialog').close();
              await loadRiskResults();
              if (!document.getElementById('audit-panel').hidden) await loadAuditLog();
            } catch {
              error.textContent = 'Could not reach the service. Check your connection and try again.';
              error.hidden = false;
            } finally {
              saveButton.disabled = false;
            }
          });

          async function loadRiskResults() {
            const response = await fetch('/risk-results');
            const rows = await response.json();
            renderRiskResults(rows);
            attachSortHandlers('risk', rows, renderRiskResults);
          }

          function sortRows(rows, key, direction) {
            const dir = direction === 'asc' ? 1 : -1;

            return [...rows].sort((a, b) => {
              let left = a[key];
              let right = b[key];

              if (key === 'event_date' || key === 'invoice_date' || key === 'previous_invoice_date') {
                left = Date.parse(left || '1970-01-01');
                right = Date.parse(right || '1970-01-01');
              } else if (key === 'risk_score' || key === 'taxpayer_id' || key === 'buyer_taxpayer_id' || key === 'occurrence_count' || key === 'days_since_previous_invoice' || key === 'etims_taxable_amount' || key === 'customs_value' || key === 'variance') {
                left = Number(left || 0);
                right = Number(right || 0);
              } else if (Array.isArray(left)) {
                left = left.join(', ');
                right = Array.isArray(right) ? right.join(', ') : right;
              }

              if (left < right) return -1 * dir;
              if (left > right) return 1 * dir;
              return 0;
            });
          }

          function attachSortHandlers(tableKey, rows, renderFunc) {
            const table = document.querySelector(`table[data-table-key="${tableKey}"]`);
            if (!table) return;

            table.querySelectorAll('th[data-sort-key]').forEach((header) => {
              header.style.cursor = 'pointer';
              header.addEventListener('click', () => {
                const key = header.dataset.sortKey;
                const current = sortState[tableKey];

                if (current.key === key) {
                  current.direction = current.direction === 'asc' ? 'desc' : 'asc';
                } else {
                  current.key = key;
                  current.direction = 'asc';
                }

                renderFunc(rows, current.key, current.direction);
              });
            });
          }

          function renderFindingsTable(rows, key = 'taxpayer_id', direction = 'asc', filter = 'anomaly') {
            const tbody = document.getElementById('findings-body');
            if (!tbody) return;

            const filtered = rows.filter((row) => {
              if (filter === 'all') return true;
              if (filter === 'anomaly') return row.finding_type !== 'matched';
              if (filter === 'matched') return row.finding_type === 'matched';
              return true;
            });

            const sorted = sortRows(filtered, key, direction);
            tbody.innerHTML = '';

            if (!sorted.length) {
              tbody.innerHTML = '<tr><td colspan="6">No records match this filter</td></tr>';
              return;
            }

            sorted.forEach((row) => {
              const tr = document.createElement('tr');
              tr._rowData = row;
              tr.innerHTML = formatFinding(row);
              tr.addEventListener('click', () => showDetail(row));
              tbody.appendChild(tr);
            });
          }

          function renderGenericTable(tableKey, endpoint, formatter, columns, rowsOverride) {
            const tbody = document.getElementById(`${tableKey}-body`);
            if (!tbody) return;

            const render = (rows, key = sortState[tableKey].key, direction = sortState[tableKey].direction) => {
              const sorted = sortRows(rows, key, direction);
              tbody.innerHTML = '';
              if (!sorted.length) {
                tbody.innerHTML = `<tr><td colspan="${columns}">No records</td></tr>`;
                return;
              }
              sorted.forEach((row) => {
                const tr = document.createElement('tr');
                tr._rowData = row;
                tr.innerHTML = formatter(row);
                tr.addEventListener('click', () => showDetail(row));
                tbody.appendChild(tr);
              });
            };

            if (rowsOverride) {
              render(rowsOverride);
              attachSortHandlers(tableKey, rowsOverride, render);
              return;
            }

            fetch(endpoint)
              .then((response) => response.json())
              .then((rows) => {
                render(rows);
                attachSortHandlers(tableKey, rows, render);
              })
              .catch(() => {
                tbody.innerHTML = `<tr><td colspan="${columns}">Unable to load data</td></tr>`;
              });
          }

          function formatFinding(row) {
            const type = row.finding_type;
            const labelMap = {
              matched: 'Matched',
              amount_mismatch: 'Amount mismatch',
              missing_etims_purchase: 'Missing ETIMS purchase',
              missing_customs_support: 'Missing customs support'
            };
            const cls = type === 'matched' ? 'matched' : type.includes('missing') ? 'alert' : 'warning';
            const etims = Number(row.etims_taxable_amount || 0);
            const customs = Number(row.customs_value || 0);
            const variance = Math.abs(etims - customs);
            const risk = computeRiskScore(row);
            return `
              <td>${row.taxpayer_id}</td>
              <td>${row.event_date}</td>
              <td class="status ${cls}"><span class="finding-label">${labelMap[type] || type}</span></td>
              <td><span class="risk-pill ${cls}">${risk}/100</span></td>
              <td>${formatMoney(etims)}</td>
              <td>${formatMoney(customs)}</td>
              <td>${formatMoney(variance)}</td>
            `;
          }

          function formatDuplicate(row) {
            return `
              <td>${row.invoice_number}</td>
              <td>${row.occurrence_count}</td>
              <td>${row.buyer_taxpayer_ids ? row.buyer_taxpayer_ids.join(', ') : '-'}</td>
            `;
          }

          function formatGap(row) {
            return `
              <td>${row.buyer_taxpayer_id}</td>
              <td>${row.invoice_number}</td>
              <td>${row.invoice_date}</td>
              <td>${row.previous_invoice_date}</td>
              <td>${row.days_since_previous_invoice}</td>
            `;
          }

          function bindFilterButtons() {
            const buttons = document.querySelectorAll('.filter-btn');
            buttons.forEach((button) => {
              button.addEventListener('click', () => {
                buttons.forEach((btn) => btn.classList.toggle('active', btn === button));
                const filter = button.dataset.filter;
                fetch('/findings')
                  .then((response) => response.json())
                  .then((rows) => {
                    const enriched = rows.map((row) => ({ ...row, risk_score: computeRiskScore(row) }));
                    renderPriorityList(enriched);
                    renderFindingsTable(enriched, sortState.findings.key, sortState.findings.direction, filter);
                  })
                  .catch(() => {
                    document.getElementById('findings-body').innerHTML = '<tr><td colspan="7">Unable to load findings</td></tr>';
                  });
              });
            });
          }

          const pageShell = document.querySelector('.page-shell');
          document.getElementById('print-report').addEventListener('click', () => window.print());
          document.getElementById('executive-print').addEventListener('click', () => window.print());
          document.getElementById('executive-toggle').addEventListener('click', () => {
            const isExecutive = pageShell.classList.toggle('executive-mode');
            document.getElementById('executive-toggle').textContent = isExecutive ? 'Detailed view' : 'Executive view';
          });

          refreshAdminSession().then(async (user) => {
            if (!user) {
              window.location.replace('/login');
              return;
            }
            if (user.role === 'executive') {
              pageShell.classList.add('executive-access', 'executive-mode');
              document.getElementById('dashboard-title').textContent = 'Executive Overview';
              document.getElementById('dashboard-subtitle').textContent =
                'Portfolio-level tax compliance and reconciliation indicators. Detailed taxpayer records are not available in this role.';
            } else {
              bindFilterButtons();
              bindTaxpayerSearch();
            }
            pageShell.classList.add('ready');
            await loadSummary();
            if (user.role === 'administrator') {
              await Promise.all([loadRiskResults(), loadInvoices()]);
              loadFindings(true);
              renderGenericTable('duplicates', '/duplicate-invoices', formatDuplicate, 3);
              renderGenericTable('gaps', '/timing-gaps', formatGap, 5);
            }
          });
        </script>
      </body>
    </html>
    """


@app.get("/summary")
def get_summary(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS total_findings FROM audit.reconciliation_findings")
            total_findings = cur.fetchone()["total_findings"]

            cur.execute("SELECT COUNT(*) AS anomaly_findings FROM audit.reconciliation_findings WHERE finding_type <> 'matched'")
            anomaly_findings = cur.fetchone()["anomaly_findings"]

            cur.execute("SELECT COUNT(*) AS matched_findings FROM audit.reconciliation_findings WHERE finding_type = 'matched'")
            matched_findings = cur.fetchone()["matched_findings"]

            cur.execute("SELECT COUNT(*) AS total_duplicates FROM audit.duplicate_invoice_numbers")
            total_duplicates = cur.fetchone()["total_duplicates"]

            cur.execute("SELECT COUNT(*) AS total_timing_gaps FROM audit.invoice_timing_gaps")
            total_timing_gaps = cur.fetchone()["total_timing_gaps"]

            cur.execute("SELECT COUNT(*) AS total_taxpayers FROM core.taxpayer")
            total_taxpayers = cur.fetchone()["total_taxpayers"]

            cur.execute("SELECT COUNT(*) AS flagged_taxpayers FROM audit.risk_results WHERE risk_score > 0")
            flagged_taxpayers = cur.fetchone()["flagged_taxpayers"]

            cur.execute("SELECT COALESCE(SUM(variance), 0) AS total_sales_variance FROM audit.sales_mismatches")
            total_sales_variance = cur.fetchone()["total_sales_variance"]

    return {
        "total_findings": total_findings,
        "anomaly_findings": anomaly_findings,
        "matched_findings": matched_findings,
        "total_duplicates": total_duplicates,
        "total_timing_gaps": total_timing_gaps,
        "total_taxpayers": total_taxpayers,
        "flagged_taxpayers": flagged_taxpayers,
        "total_sales_variance": total_sales_variance,
    }


@app.get("/health")
def health() -> dict[str, Any]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 AS ok")
            result = cur.fetchone()
    return {"status": "ok", "database": result}


@app.get("/findings")
def get_findings(user: dict[str, Any] = Depends(current_admin)) -> list[dict[str, Any]]:
    query = "SELECT * FROM audit.reconciliation_findings ORDER BY taxpayer_id, event_date"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchall()


@app.get("/taxpayers/search")
def search_taxpayers(q: str = "", user: dict[str, Any] = Depends(current_admin)) -> list[dict[str, Any]]:
    query = """
        SELECT
            t.taxpayer_id,
            t.kra_pin,
            t.legal_name,
            COALESCE(s.recorded_sales, 0) AS recorded_sales,
            COALESCE(s.declared_sales, 0) AS declared_sales,
            COALESCE(s.sales_variance, 0) AS sales_variance,
            COALESCE(r.risk_score, 0) AS risk_score,
            COALESCE(r.risk_level, 'low') AS risk_level,
            COALESCE(r.review_status, 'pending') AS review_status,
            COALESCE(r.reason, 'No compliance indicator triggered') AS reason
        FROM core.taxpayer t
        LEFT JOIN (
            SELECT
                i.seller_taxpayer_id AS taxpayer_id,
                SUM(i.taxable_amount) AS recorded_sales,
                SUM(r.declared_sales) AS declared_sales,
                SUM(i.taxable_amount) - SUM(r.declared_sales) AS sales_variance
            FROM source.etims_invoice i
            JOIN source.tax_return r
              ON r.taxpayer_id = i.seller_taxpayer_id
             AND r.tax_period = DATE_TRUNC('month', i.invoice_date)::DATE
            GROUP BY i.seller_taxpayer_id
        ) s ON s.taxpayer_id = t.taxpayer_id
        LEFT JOIN audit.risk_results r ON r.taxpayer_id = t.taxpayer_id
        WHERE (%s = '' OR t.kra_pin ILIKE %s OR t.legal_name ILIKE %s)
        ORDER BY COALESCE(r.risk_score, 0) DESC, t.legal_name
        LIMIT 25
    """
    pattern = f"%{q}%"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, (q, pattern, pattern))
            return cur.fetchall()


@app.get("/duplicate-invoices")
def get_duplicate_invoices(user: dict[str, Any] = Depends(current_admin)) -> list[dict[str, Any]]:
    query = "SELECT * FROM audit.duplicate_invoice_numbers ORDER BY invoice_number"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchall()


@app.get("/timing-gaps")
def get_timing_gaps(user: dict[str, Any] = Depends(current_admin)) -> list[dict[str, Any]]:
    query = "SELECT * FROM audit.invoice_timing_gaps ORDER BY buyer_taxpayer_id, invoice_date"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchall()

@app.get("/sales-mismatches")
def get_sales_mismatches(user: dict[str, Any] = Depends(current_admin)) -> list[dict[str, Any]]:
    query = "SELECT * FROM audit.sales_mismatches ORDER BY taxpayer_id, tax_period"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchall()


@app.get("/risk-results")
def get_risk_results(user: dict[str, Any] = Depends(current_admin)) -> list[dict[str, Any]]:
    query = "SELECT * FROM audit.risk_results ORDER BY risk_score DESC, taxpayer_id"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchall()


@app.get("/invoices")
def get_invoices(user: dict[str, Any] = Depends(current_admin)) -> list[dict[str, Any]]:
    query = """SELECT invoice_id, invoice_number, seller_taxpayer_id, buyer_taxpayer_id,
                      invoice_date, taxable_amount, output_vat, item_description
               FROM source.etims_invoice ORDER BY invoice_date DESC, invoice_id DESC LIMIT 500"""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            return cur.fetchall()


@app.patch("/invoices/{invoice_id}")
def update_invoice(
    invoice_id: int,
    payload: dict[str, Any] = Body(...),
    admin: dict[str, Any] = Depends(current_admin),
) -> dict[str, Any]:
    field_validators = {
        "invoice_number": lambda value: value.strip() if isinstance(value, str) else None,
        "seller_taxpayer_id": lambda value: int(value) if not isinstance(value, bool) and str(value).isdigit() else None,
        "buyer_taxpayer_id": lambda value: int(value) if not isinstance(value, bool) and str(value).isdigit() else None,
        "invoice_date": lambda value: date.fromisoformat(value) if isinstance(value, str) else None,
        "taxable_amount": lambda value: Decimal(str(value)),
        "output_vat": lambda value: Decimal(str(value)),
        "item_description": lambda value: value if isinstance(value, str) else None,
    }
    if not payload:
        raise HTTPException(status_code=400, detail="Provide at least one invoice field to update")
    unknown_fields = set(payload) - field_validators.keys()
    if unknown_fields:
        raise HTTPException(status_code=400, detail=f"Fields cannot be updated: {', '.join(sorted(unknown_fields))}")

    updated_values: dict[str, Any] = {}
    try:
        for field, value in payload.items():
            normalized = field_validators[field](value)
            if normalized is None or (field == "invoice_number" and not normalized):
                raise ValueError
            if field in {"seller_taxpayer_id", "buyer_taxpayer_id"} and normalized <= 0:
                raise ValueError
            if field in {"taxable_amount", "output_vat"} and (not normalized.is_finite() or normalized < 0):
                raise ValueError
            if field in {"taxable_amount", "output_vat"} and (
              normalized > Decimal("9999999999999999.99")
              or normalized != normalized.quantize(Decimal("0.01"))
            ):
              raise ValueError
            updated_values[field] = normalized
    except (TypeError, ValueError, InvalidOperation):
        raise HTTPException(status_code=400, detail="One or more invoice fields have invalid values") from None

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT invoice_id, invoice_number, seller_taxpayer_id, buyer_taxpayer_id, invoice_date, taxable_amount, output_vat, item_description FROM source.etims_invoice WHERE invoice_id = %s FOR UPDATE",
                    (invoice_id,),
                )
                previous = cur.fetchone()
                if previous is None:
                    raise HTTPException(status_code=404, detail="Invoice not found")

                taxpayer_ids = {
                    updated_values[field]
                    for field in ("seller_taxpayer_id", "buyer_taxpayer_id")
                    if field in updated_values
                }
                if taxpayer_ids:
                    cur.execute(
                        "SELECT taxpayer_id FROM core.taxpayer WHERE taxpayer_id = ANY(%s)",
                        (list(taxpayer_ids),),
                    )
                    found_taxpayer_ids = {row["taxpayer_id"] for row in cur.fetchall()}
                    if found_taxpayer_ids != taxpayer_ids:
                        raise HTTPException(status_code=400, detail="Seller or buyer taxpayer does not exist")

                old_values = {
                    field: previous[field]
                    for field, value in updated_values.items()
                    if previous[field] != value
                }
                if not old_values:
                    return previous

                changed_values = {field: updated_values[field] for field in old_values}
                assignments = ", ".join(f"{field} = %s" for field in changed_values)
                cur.execute(
                    f"UPDATE source.etims_invoice SET {assignments} WHERE invoice_id = %s RETURNING invoice_id, invoice_number, seller_taxpayer_id, buyer_taxpayer_id, invoice_date, taxable_amount, output_vat, item_description",
                    (*changed_values.values(), invoice_id),
                )
                updated = cur.fetchone()
                persisted_values = {field: updated[field] for field in changed_values}
                cur.execute(
                    """INSERT INTO audit.admin_change_log
                       (administrator_id, action, entity_type, entity_id, old_values, new_values)
                       VALUES (%s, 'invoice.updated', 'invoice', %s, %s::jsonb, %s::jsonb)""",
                    (
                        admin["administrator_id"],
                        str(invoice_id),
                        json.dumps(old_values, default=str),
                        json.dumps(persisted_values, default=str),
                    ),
                )
                return updated
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="That invoice number already exists for this seller") from None


@app.patch("/case-reviews/{taxpayer_id}")
def update_case_review(
  taxpayer_id: int,
  payload: dict[str, str] = Body(...),
  admin: dict[str, Any] = Depends(current_admin),
) -> dict[str, Any]:
    status = payload.get("review_status", "pending")
    if status not in {"pending", "reviewed"}:
        raise HTTPException(status_code=400, detail="review_status must be pending or reviewed")

    comments = payload.get("reviewer_comments")
    query = """
        INSERT INTO audit.case_review (taxpayer_id, review_status, reviewer_comments)
        VALUES (%s, %s, %s)
        ON CONFLICT (taxpayer_id) DO UPDATE SET
            review_status = EXCLUDED.review_status,
            reviewer_comments = EXCLUDED.reviewer_comments,
            updated_at = now()
        RETURNING case_id, taxpayer_id, review_status, reviewer_comments, updated_at
    """
    with get_connection() as conn:
      with conn.cursor() as cur:
        cur.execute(
          "SELECT taxpayer_id FROM core.taxpayer WHERE taxpayer_id = %s FOR UPDATE",
          (taxpayer_id,),
        )
        if cur.fetchone() is None:
          raise HTTPException(status_code=404, detail="Taxpayer not found")
        cur.execute(
          "SELECT review_status, reviewer_comments FROM audit.case_review WHERE taxpayer_id = %s FOR UPDATE",
          (taxpayer_id,),
        )
        previous = cur.fetchone()
        cur.execute(query, (taxpayer_id, status, comments))
        updated = cur.fetchone()
        cur.execute(
          """INSERT INTO audit.admin_change_log
             (administrator_id, action, entity_type, entity_id, old_values, new_values)
             VALUES (%s, 'case_review.updated', 'case_review', %s, %s::jsonb, %s::jsonb)""",
          (
            admin["administrator_id"],
            str(taxpayer_id),
            json.dumps(previous),
            json.dumps({"review_status": updated["review_status"], "reviewer_comments": updated["reviewer_comments"]}),
          ),
        )
        return updated
