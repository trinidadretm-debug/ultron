"""Conexión con la cuenta de Google del señor (Documentos, Hojas y Presentaciones).

  * El señor inicia sesión en la página de Google, en su navegador: Ultron nunca ve la contraseña.
  * Permiso drive.file: solo los archivos que Ultron crea o que el señor elige en el selector de Google. Nada más de su Drive.
  * La credencial y la llave de acceso se guardan cifradas con la protección de Windows (core/secret.py).
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable

import httpx

from .. import settings
from .secret import protect, unprotect

log = logging.getLogger("utron.google")

SCOPE = "https://www.googleapis.com/auth/drive.file"
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
MIME = {"doc": "application/vnd.google-apps.document", "sheet": "application/vnd.google-apps.spreadsheet",
        "slides": "application/vnd.google-apps.presentation"}
KIND = {v: k for k, v in MIME.items()}
NAMES = {"doc": "Documentos de Google", "sheet": "Hojas de cálculo de Google", "slides": "Presentaciones de Google"}
WAIT = 300                                                         # segundos para iniciar sesión o elegir un archivo

_token: dict = {}
_lock = threading.Lock()


class GoogleError(Exception):
    """Fallo con un mensaje claro para el señor."""


NOT_READY = ("Falta preparar la conexión con Google: ⚙ → GOOGLE, y allí «ELEGIR CREDENCIAL». Los pasos están en esa pestaña y en la guía. "
             "Solo puede hacerlo el señor.")


# ---------------------------------------------------------------- credencial y estado
def save_credential(text: str) -> dict:
    """Archivo JSON de Google Cloud (cliente de tipo «App de escritorio»)."""
    try:
        data = json.loads(text)
    except ValueError:
        return {"error": "Ese archivo no es la credencial de Google: debe ser el .json que se descarga al crear el cliente."}
    c = data.get("installed") if isinstance(data, dict) else None
    if not c:
        web = isinstance(data, dict) and "web" in data
        return {"error": "Esa credencial es de tipo «Aplicación web». Cree otra de tipo «App de escritorio»." if web
                else "Ese archivo no es una credencial de «App de escritorio» de Google."}
    cid, sec = str(c.get("client_id") or ""), str(c.get("client_secret") or "")
    if not re.fullmatch(r"[\w.-]+\.apps\.googleusercontent\.com", cid) or not sec:
        return {"error": "A la credencial le faltan datos. Descárguela de nuevo desde Google Cloud."}
    with _lock:
        _token.clear()
    settings.update("google", {"client_id": cid, "client_secret": protect(sec), "refresh": "", "account": ""})
    return info()


def info() -> dict:
    s = settings.section("google")
    return {"ready": bool(s["client_id"] and unprotect(s["client_secret"])), "connected": bool(unprotect(s["refresh"])), "account": s["account"]}


def disconnect() -> dict:
    """Retira el permiso en Google y olvida la llave. La credencial se conserva para poder volver a conectar."""
    key = unprotect(settings.section("google")["refresh"])
    settings.update("google", {"refresh": "", "account": ""})
    with _lock:
        _token.clear()
    out = info()
    if key:
        try:
            ok = httpx.post(REVOKE, data={"token": key}, timeout=15).status_code == 200
        except httpx.HTTPError:
            ok = False
        if not ok:
            out["aviso"] = "Olvidé el acceso aquí, pero no pude avisar a Google. Quítelo también en myaccount.google.com/permissions."
    return out


# ---------------------------------------------------------------- inicio de sesión y selector
_PAGE = ("<!doctype html><meta charset=utf-8><title>Ultron</title><body style='background:#0b0f14;color:#e8f1ff;font:18px system-ui;"
         "display:grid;place-items:center;height:95vh;text-align:center'><div><h2>{}</h2><p>{}</p></div>")


def authorize(pick: str = "", file_id: str = "", aborted: Callable[[], bool] = lambda: False) -> list[str]:
    """Abre la página de Google. Con `pick` (doc, sheet, slides o any) enseña además el selector: devuelve los archivos elegidos."""
    s = settings.section("google")
    secret = unprotect(s["client_secret"])
    if not s["client_id"] or not secret:
        raise GoogleError(NOT_READY)
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
    got: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):                                 # la dirección lleva el código: no va al registro
            pass

        def do_GET(self):
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
            good = secrets.compare_digest(q.get("state", ""), state) and ("code" in q or "error" in q)
            if good:
                got.update(q)
            msg = ("Listo, señor", "Ya puede cerrar esta pestaña y volver a Ultron.") if good and "code" in q else \
                ("No se concedió el permiso", "Puede cerrar esta pestaña.") if good else ("Dirección no válida", "")
            body = _PAGE.format(*map(html.escape, msg)).encode("utf-8")
            self.send_response(200 if good else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    srv.timeout = 0.5
    redirect = f"http://127.0.0.1:{srv.server_port}"
    params = {"client_id": s["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPE, "access_type": "offline",
              "prompt": "consent", "state": state, "code_challenge_method": "S256",
              "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()}
    if s["account"]:
        params["login_hint"] = s["account"]
    if pick:
        params["trigger_onepick"] = "true"
        params["mimetypes"] = MIME.get(pick) or ",".join(MIME.values())
        if file_id:
            params["file_ids"] = file_id
    try:
        webbrowser.open(f"{AUTH}?{urllib.parse.urlencode(params)}")
        end = time.time() + WAIT
        while not got:
            if aborted():
                raise InterruptedError
            if time.time() > end:
                raise GoogleError("No llegó la respuesta de Google en 5 minutos. Pídamelo otra vez cuando quiera.")
            srv.handle_request()
    finally:
        srv.server_close()
    if "code" not in got:
        raise GoogleError("El señor no concedió el permiso en la página de Google: no se hizo nada.")
    data = _token_request({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": redirect, "code_verifier": verifier,
                           "client_id": s["client_id"], "client_secret": secret})
    if SCOPE not in str(data.get("scope", SCOPE)):
        raise GoogleError("Falta marcar el permiso de Drive en la página de Google. Inténtelo de nuevo.")
    with _lock:
        _token.update(value=data["access_token"], until=time.time() + int(data.get("expires_in", 3600)) - 90)
    if data.get("refresh_token"):
        settings.update("google", {"refresh": protect(data["refresh_token"])})
    try:
        user = call("GET", f"{DRIVE}/about", params={"fields": "user(emailAddress)"})["user"]["emailAddress"]
        settings.update("google", {"account": user})
    except (GoogleError, KeyError):
        pass
    return [x for x in got.get("picked_file_ids", "").split(",") if x]


def _token_request(form: dict) -> dict:
    try:
        r = httpx.post(TOKEN, data=form, timeout=30)
        data = r.json()
    except (httpx.HTTPError, ValueError):
        raise GoogleError("No hay conexión con Google. Compruebe su internet.")
    if r.status_code != 200:
        if data.get("error") == "invalid_grant":
            settings.update("google", {"refresh": ""})
            raise GoogleError("El permiso de Google caducó o se retiró. Hay que conectar otra vez en ⚙ → GOOGLE. Si pasa cada 7 días, "
                              "el proyecto de Google sigue «En prueba»: en Google Cloud, Público → «Publicar aplicación».")
        raise GoogleError(f"Google rechazó la credencial ({data.get('error', r.status_code)}). Vuelva a elegirla en ⚙ → GOOGLE.")
    return data


def _access() -> str:
    with _lock:
        if _token.get("until", 0) > time.time():
            return _token["value"]
    s = settings.section("google")
    key, secret = unprotect(s["refresh"]), unprotect(s["client_secret"])
    if not secret:
        raise GoogleError(NOT_READY)
    if not key:
        raise GoogleError("Google no está conectado. Conéctelo en ⚙ → GOOGLE.")
    data = _token_request({"grant_type": "refresh_token", "refresh_token": key, "client_id": s["client_id"], "client_secret": secret})
    with _lock:
        _token.update(value=data["access_token"], until=time.time() + int(data.get("expires_in", 3600)) - 90)
        return _token["value"]


# ---------------------------------------------------------------- llamadas
class NotFound(GoogleError):
    pass


def call(method: str, url: str, **kw) -> dict:
    """Llamada a las API de Google con reintentos cuando pide esperar. Los errores salen en claro, sin datos de acceso."""
    for attempt in range(4):
        try:
            r = httpx.request(method, url, headers={"Authorization": f"Bearer {_access()}", **kw.get("headers", {})}, timeout=90,
                              **{k: v for k, v in kw.items() if k != "headers"})
        except httpx.HTTPError as e:
            raise GoogleError("No hay conexión con Google o tardó demasiado. Compruebe su internet.") from e
        if r.status_code == 401 and attempt == 0:
            with _lock:
                _token.clear()
            continue
        # repetir una escritura tras un 5xx podría duplicarla: solo se repiten las lecturas y los «espera»
        if attempt < 3 and (r.status_code == 429 or (r.status_code >= 500 and method == "GET")):
            time.sleep(2 ** attempt)
            continue
        break
    if r.status_code < 300:
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else {}
    try:
        err = r.json()["error"]
        msg = str(err.get("message", ""))
    except (ValueError, KeyError, AttributeError, TypeError):
        msg = ""
    if r.status_code == 404:
        raise NotFound("Ultron no tiene acceso a ese archivo de Google o ya no existe.")
    if "has not been used in project" in msg or "it is disabled" in msg:
        api = re.search(r"Google (\w+) API", msg)
        raise GoogleError(f"Falta habilitar la API de Google {api[1] if api else ''} en el proyecto de Google Cloud del señor (paso 2 de la guía, "
                          "⚙ → GOOGLE). Tarda un par de minutos en activarse.")
    if r.status_code == 403:
        raise GoogleError(f"Google no permite ese cambio: {msg[:200] or 'sin permiso para editar'}.")
    raise GoogleError(f"Google respondió con un error ({r.status_code}): {msg[:300]}")


# ---------------------------------------------------------------- archivos
_LINK_RX = re.compile(r"https?://docs\.google\.com/(document|spreadsheets|presentation)/(?:u/\d+/)?d/([\w-]{20,})")
_FIELDS = "id,name,mimeType,modifiedTime,webViewLink,capabilities(canEdit)"


def is_ref(path) -> bool:
    return bool(re.match(r"\s*(google\s*:|https?://docs\.google\.com/)", str(path or ""), re.I))


def split_ref(path: str) -> tuple[str, str, str]:
    """(nombre, clase, id). «google:gastos.xlsx», o un enlace de Google."""
    if m := _LINK_RX.search(path):
        return "", {"document": "doc", "spreadsheets": "sheet", "presentation": "slides"}[m[1]], m[2]
    name = re.sub(r"^\s*google\s*:\s*[/\\]*", "", path, flags=re.I).strip()
    m = re.search(r"\.(docx?|xlsx?|pptx?|gdoc|gsheet|gslides|csv|md|txt)$", name, re.I)
    kind = ""
    if m:
        name, ext = name[:m.start()].strip(), m[1].lower()
        kind = "sheet" if ext in ("xls", "xlsx", "gsheet", "csv") else "slides" if ext in ("ppt", "pptx", "gslides") else "doc"
    return re.split(r"[\\/]", name)[-1], kind, ""


def files(name: str = "", kind: str = "") -> list[dict]:
    kinds = [MIME[kind]] if kind else list(MIME.values())
    q = "trashed = false and (" + " or ".join(f"mimeType = '{m}'" for m in kinds) + ")"
    if name:
        q += " and name contains '" + name.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return call("GET", f"{DRIVE}/files", params={"q": q, "pageSize": 50, "orderBy": "modifiedTime desc", "fields": f"files({_FIELDS})"}).get("files", [])


def get(file_id: str) -> dict:
    return call("GET", f"{DRIVE}/files/{file_id}", params={"fields": _FIELDS})


def upload(name: str, kind: str, data: bytes, mime: str) -> dict:
    """Sube un archivo de Office o Markdown convertido al formato de Google."""
    mark = f"ultron{secrets.token_hex(12)}"
    meta = json.dumps({"name": name, "mimeType": MIME[kind]}, ensure_ascii=False).encode("utf-8")
    body = (b"--" + mark.encode() + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n" + meta + b"\r\n--" + mark.encode()
            + b"\r\nContent-Type: " + mime.encode() + b"\r\n\r\n" + data + b"\r\n--" + mark.encode() + b"--")
    return call("POST", f"{UPLOAD}/files", params={"uploadType": "multipart", "fields": _FIELDS}, content=body,
                headers={"Content-Type": f"multipart/related; boundary={mark}"})


def copy(file_id: str, name: str) -> dict:
    return call("POST", f"{DRIVE}/files/{file_id}/copy", params={"fields": _FIELDS}, json={"name": name})


def remove_own_copy(file_id: str) -> None:
    """Borra una copia de ensayo creada por Ultron en esta misma operación."""
    try:
        call("DELETE", f"{DRIVE}/files/{file_id}")
    except GoogleError as e:
        log.warning("No se pudo borrar la copia de ensayo de Google: %s", e)


def find(path: str, notify: Callable[[str], None] = lambda t: None, aborted: Callable[[], bool] = lambda: False) -> dict:
    """El archivo que dice el señor. Si Ultron no tiene acceso a él, abre el selector de Google para que lo elija."""
    name, kind, fid = split_ref(path)
    connected = info()["connected"]
    if not info()["ready"]:
        raise GoogleError(NOT_READY)
    if connected:
        if fid:
            try:
                return _native(get(fid))
            except NotFound:
                pass
        else:
            low = name.casefold()
            found = files(name, kind) if name else files("", kind)
            exact = [f for f in found if f["name"].casefold() == low]
            hit = exact or found
            if name and len(hit) == 1:
                return hit[0]
            if len(hit) > 1:
                raise GoogleError(("Hay varios archivos con ese nombre" if name else "Falta decir qué archivo") + ": pregunta al señor cuál y usa su enlace en path. "
                                  + "; ".join(f"«{f['name']}» ({f['modifiedTime'][:16].replace('T', ' ')}) {f['webViewLink']}" for f in hit[:8]))
    notify(f"Elija {'el archivo «' + name + '»' if name else 'el archivo'} en la ventana de Google que se abrió en su navegador")
    ids = authorize(kind or "any", fid, aborted)
    if not ids:
        raise GoogleError("No se eligió ningún archivo en Google.")
    return _native(get(ids[0]))


def _native(f: dict) -> dict:
    if f.get("mimeType") not in KIND:
        raise GoogleError(f"«{f.get('name')}» está en Drive, pero no es un documento, hoja o presentación de Google. Ábralo en Drive con «Guardar como "
                          "documento de Google», o descárguelo y trabajo con el archivo en el PC.")
    return f
