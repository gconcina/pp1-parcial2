"""Configuración de seguridad de la aplicación Lúmen.

Este módulo centraliza las protecciones pedidas en el parcial:

- Sesiones seguras: cookie HttpOnly y SameSite para reducir riesgo de robo
  de sesión y envío cross-site.
- CSRF: Flask-WTF exige un token válido en requests POST.
- CSP (Content-Security-Policy): limita desde dónde se pueden cargar scripts,
  estilos, imágenes, etc.
- Rate limiting: Flask-Limiter limita la cantidad de requests por IP.
- Anti clickjacking: cabecera X-Frame-Options para evitar iframes externos.
- Cabeceras extra: X-Content-Type-Options para evitar MIME sniffing.
- CORS: cabeceras Access-Control-Allow-* para controlar acceso cross-origin.
- Cache-Control: política de caché explícita en respuestas.
"""

from flask import jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFError, CSRFProtect

# Extensión de Flask-WTF que valida tokens CSRF.
csrf = CSRFProtect()

# Limitador de requests por IP.
# default_limits aplica a todas las rutas salvo que una ruta defina su propio límite.
# storage_uri="memory://" guarda contadores en memoria (simple para desarrollo/tests).
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["200 per hour"],
    storage_uri="memory://",
)

# Política CSP: whitelist de orígenes permitidos.
# - scripts propios y CDN de Bootstrap;
# - estilos propios + Bootstrap + FontAwesome (+ inline por compatibilidad);
# - fuentes propias y FontAwesome;
# - imágenes propias, https y data: (catálogo + previews locales);
# - media propia/data/blob para archivos multimedia subidos;
# - no permite embeber la app en iframes de otros sitios.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
    "font-src 'self' https://cdnjs.cloudflare.com; "
    "img-src 'self' https: data: blob:; "
    "media-src 'self' data: blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "base-uri 'self'"
)


def init_security(app):
    """Activa todas las protecciones sobre la aplicación Flask."""

    # --- Configuración de cookies de sesión ---
    # HttpOnly: JavaScript no puede leer la cookie (mitiga robo por XSS).
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)

    # SameSite=Lax: la cookie no se envía en la mayoría de requests cross-site.
    # Se usa asignación directa porque Flask puede traer None por defecto y
    # setdefault no reemplaza un valor existente.
    if app.config.get("SESSION_COOKIE_SAMESITE") is None:
        app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    # Secure=False para localhost HTTP. En producción HTTPS debe ser True.
    app.config.setdefault("SESSION_COOKIE_SECURE", False)

    # Por defecto el rate limit está habilitado; los tests pueden desactivarlo.
    app.config.setdefault("RATELIMIT_ENABLED", True)

    # Inicializa extensiones con la app.
    csrf.init_app(app)
    limiter.init_app(app)

    @app.errorhandler(CSRFError)
    def csrf_error(error):
        """Responde con JSON claro cuando falta o es inválido el token CSRF."""
        return jsonify({"error": "Token CSRF inválido o faltante"}), 400

    @app.errorhandler(429)
    def too_many_requests(error):
        """Responde con JSON cuando se supera el límite de requests."""
        return jsonify(
            {"error": "Demasiadas peticiones. Esperá un momento e intentá de nuevo."}
        ), 429

    @app.after_request
    def add_security_headers(response):
        """Agrega cabeceras de seguridad a todas las respuestas HTTP."""
        # CSP limita orígenes de recursos.
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        # Evita que la página sea embebida en un iframe (clickjacking).
        response.headers["X-Frame-Options"] = "DENY"
        # Evita que el navegador "adivine" el tipo MIME.
        response.headers["X-Content-Type-Options"] = "nosniff"

        # --- CORS (Cross-Origin Resource Sharing) ---
        # Permite requests cross-origin controlados (útil para evaluación/API).
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-CSRFToken"

        # --- Cache-Control ---
        # Para respuestas dinámicas/API se evita cache stale; archivos estáticos
        # pueden ser cacheados por el navegador por un tiempo corto.
        if request.path.startswith("/static/") or request.path.startswith("/uploads/"):
            response.headers["Cache-Control"] = "public, max-age=3600"
        else:
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"

        return response

    @app.route("/api/<path:_any>", methods=["OPTIONS"])
    def cors_preflight(_any):
        """Responde preflight CORS para endpoints /api/*."""
        return ("", 204)
