"""Capa HTTP: página de la tienda y API JSON para Lúmen.

Este archivo define el Blueprint `main` y todas las rutas:
- GET /                -> renderiza la página HTML
- GET /api/products    -> devuelve catálogo (con filtros por query params)
- GET /api/categories  -> devuelve categorías disponibles
- POST /api/checkout   -> valida carrito, descuenta stock y crea pedido
- GET /api/orders/<n>  -> consulta un pedido creado
- POST /api/chat       -> asistente simple basado en reglas

También contiene funciones auxiliares para parsear precios, redondear dinero,
generar números de pedido y buscar productos para el chat.
"""

import json
import os
import secrets
import subprocess
import tempfile
import wave
from decimal import ROUND_HALF_UP, Decimal

import re
from uuid import uuid4

from flask import Blueprint, current_app, jsonify, render_template, request, send_from_directory
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from models import Order, OrderItem, Product, Submission, db
from security import limiter

# Tasa de IVA fija aplicada sobre el subtotal (21%).
TAX_RATE = Decimal("0.21")
# Quantum de 2 decimales para redondeo monetario.
CENT = Decimal("0.01")
# Cantidad máxima de intentos para generar un número de pedido no usado.
ORDER_NUMBER_ATTEMPTS = 10

# Extensiones multimedia permitidas para el formulario (input file).
ALLOWED_EXTENSIONS = {
    "png", "jpg", "jpeg", "gif", "webp",
    "mp3", "wav", "ogg", "m4a",
    "mp4", "webm", "mov",
}
ALLOWED_MIME_PREFIXES = ("image/", "audio/", "video/")


# Blueprint principal: agrupa rutas para registrarlas en la app.
main = Blueprint("main", __name__)


def _parse_bound(raw):
    """Convierte un parámetro de query a Decimal (límite de precio).

    Retorna None si el valor no existe, está vacío o no es convertible.
    Esto evita romper la request por un filtro inválido.
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except (ArithmeticError, ValueError):
        return None


def _quantize(value):
    """Redondea un monto monetario a 2 decimales (regla HALF_UP)."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _generate_order_number():
    """Genera un número de pedido único con formato LUM-00000.

    Hace varios intentos para evitar colisiones con números ya existentes.
    """
    for _ in range(ORDER_NUMBER_ATTEMPTS):
        # secrets.randbelow es más seguro que random para generar números.
        candidate = f"LUM-{secrets.randbelow(100000):05d}"
        # Consulta si ya existe una orden con ese número.
        taken = db.session.scalar(
            db.select(Order.id).where(Order.order_number == candidate)
        )
        if taken is None:
            return candidate
    return None


@main.get("/")
def index():
    """Renderiza la página principal de la tienda (HTML)."""
    return render_template("parcial2.html")


@main.get("/api/products")
def list_products():
    """Devuelve el catálogo en JSON, con filtros opcionales por query string.

    Filtros soportados:
    - q: texto a buscar en título/descripción (ILIKE)
    - category: slug de categoría (o "all")
    - min_price / max_price: límites de precio
    """
    # Arranca una consulta base sobre Product.
    statement = db.select(Product)

    # Filtro por texto libre (título o descripción).
    search = (request.args.get("q") or "").strip()
    if search:
        pattern = f"%{search}%"
        statement = statement.where(
            db.or_(
                Product.title.ilike(pattern),
                Product.description.ilike(pattern),
            )
        )

    # Filtro por categoría (si no es "all").
    category = (request.args.get("category") or "").strip()
    if category and category.lower() != "all":
        statement = statement.where(Product.category == category)

    # Filtros por precio mínimo/máximo.
    min_price = _parse_bound(request.args.get("min_price"))
    if min_price is not None:
        statement = statement.where(Product.price >= min_price)

    max_price = _parse_bound(request.args.get("max_price"))
    if max_price is not None:
        statement = statement.where(Product.price <= max_price)

    # Orden estable por id para resultados predecibles.
    statement = statement.order_by(Product.id)
    products = db.session.scalars(statement).all()

    # Respuesta JSON con lista serializada y cantidad.
    return jsonify(
        {"products": [product.to_dict() for product in products],
         "count": len(products)}
    )


@main.get("/api/categories")
def list_categories():
    """Devuelve las categorías distintas presentes en el catálogo."""
    rows = db.session.execute(
        db.select(Product.category, Product.category_label)
        .distinct()
        .order_by(Product.category_label)
    ).all()

    # Convierte filas (tuplas) a objetos JSON simples.
    categories = [{"value": row[0], "label": row[1]} for row in rows]
    return jsonify({"categories": categories})


@main.post("/api/checkout")
@limiter.limit("5 per minute")
def checkout():
    """Valida un carrito, descuenta stock y persiste el pedido.

    Flujo general:
    1) Validar payload JSON.
    2) Validar cada ítem (id entero, cantidad entera > 0).
    3) Consolidar cantidades repetidas por product_id.
    4) Verificar existencia y stock suficiente.
    5) Calcular subtotal, IVA y total en el servidor.
    6) Crear Order + OrderItems y descontar stock.
    7) Confirmar con commit (reintentando si choca el número de pedido).
    """
    # silent=True evita excepción si el body no es JSON válido.
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return jsonify({"error": "'items' must be a non-empty list"}), 400

    # Diccionario para acumular cantidades por product_id.
    quantities = {}
    for raw_line in items:
        # Cada ítem debe ser un objeto/dict.
        if not isinstance(raw_line, dict):
            return jsonify({"error": "Each item must be an object"}), 400

        product_id = raw_line.get("product_id")
        quantity = raw_line.get("quantity")

        # Se rechazan bools explícitamente porque bool hereda de int en Python.
        if isinstance(product_id, bool) or not isinstance(product_id, int):
            return jsonify({"error": "product_id must be an integer"}), 400
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            return jsonify({"error": "quantity must be an integer"}), 400
        if quantity <= 0:
            return jsonify({"error": "quantity must be greater than zero"}), 400

        # Si el mismo producto viene repetido, se suman las cantidades.
        quantities[product_id] = quantities.get(product_id, 0) + quantity

    # Trae de una sola consulta todos los productos pedidos.
    products = {
        product.id: product
        for product in db.session.scalars(
            db.select(Product).where(Product.id.in_(quantities.keys()))
        ).all()
    }

    # Valida existencia y stock suficiente para cada producto solicitado.
    for product_id, quantity in quantities.items():
        product = products.get(product_id)
        if product is None:
            return jsonify({"error": f"Unknown product_id: {product_id}"}), 400
        if product.stock < quantity:
            # 409 Conflict: el pedido es válido, pero no hay stock suficiente.
            return (
                jsonify(
                    {
                        "error": (
                            f'Insufficient stock for "{product.title}". '
                            f"Available: {product.stock}."
                        ),
                        "product": {
                            "id": product.id,
                            "title": product.title,
                            "available": product.stock,
                        },
                    }
                ),
                409,
            )

    # Construye las líneas de pedido y calcula totales en el servidor.
    order_items = []
    subtotal = Decimal("0.00")
    for product_id, quantity in quantities.items():
        product = products[product_id]
        # Se convierte el precio a Decimal desde string para evitar artefactos float.
        unit_price = Decimal(str(product.price))
        line_total = _quantize(unit_price * quantity)
        subtotal += line_total
        order_items.append(
            {
                "product": product,
                "quantity": quantity,
                "unit_price": unit_price,
                "line_total": line_total,
            }
        )

    # Redondeo final de subtotal, impuesto y total.
    subtotal = _quantize(subtotal)
    tax = _quantize(subtotal * TAX_RATE)
    total = _quantize(subtotal + tax)

    # Intenta crear y guardar la orden; reintenta si colisiona order_number.
    for attempt in range(ORDER_NUMBER_ATTEMPTS):
        order_number = _generate_order_number()
        if order_number is None:
            return jsonify({"error": "Could not allocate an order number"}), 500

        # Crea la cabecera del pedido.
        order = Order(
            order_number=order_number,
            subtotal=subtotal,
            tax=tax,
            total=total,
        )
        db.session.add(order)

        # Crea cada ítem y descuenta stock del producto.
        for line in order_items:
            product = line["product"]
            product.stock -= line["quantity"]
            db.session.add(
                OrderItem(
                    order=order,
                    product_id=product.id,
                    title=product.title,
                    unit_price=line["unit_price"],
                    quantity=line["quantity"],
                    line_total=line["line_total"],
                )
            )

        try:
            # Intenta confirmar toda la transacción.
            db.session.commit()
        except IntegrityError:
            # Si hubo colisión de número de pedido, se deshace y reintenta.
            db.session.rollback()
            continue

        # 201 Created: pedido creado correctamente.
        return jsonify(order.to_dict()), 201

    # Si se agotaron los intentos, se revierte y se informa error.
    db.session.rollback()
    return jsonify({"error": "Could not allocate an order number"}), 500


@main.get("/api/orders/<order_number>")
def get_order(order_number):
    """Devuelve un pedido previamente creado por su número público."""
    order = db.session.scalar(
        db.select(Order).where(Order.order_number == order_number)
    )
    if order is None:
        return jsonify({"error": "Order not found"}), 404

    # Incluye created_at para la consulta puntual.
    return jsonify(order.to_dict(include_created_at=True)), 200


def _find_product(text):
    """Busca el producto que mejor coincide con un texto libre.

    Estrategia simple (heurística):
    1) coincidencia de título completo dentro del mensaje;
    2) palabra significativa del título (len >= 4);
    3) palabra significativa de la descripción (len >= 5).
    """
    products = db.session.scalars(db.select(Product)).all()
    low = text.lower()

    # 1) Match directo por título.
    for product in products:
        if product.title.lower() in low:
            return product

    # 2) Match por palabra del título.
    for product in products:
        for word in product.title.lower().split():
            if len(word) >= 4 and word in low:
                return product

    # 3) Match por palabra de la descripción.
    for product in products:
        for word in product.description.lower().split():
            if len(word) >= 5 and word in low:
                return product

    return None


def _match_any(text, keywords):
    """Devuelve True si alguna keyword aparece como palabra/frase completa.

    Usa límites de palabra (\b) para evitar falsos positivos
    (por ejemplo "hi" dentro de "mochila").
    """
    for keyword in keywords:
        if re.search(r"\b" + re.escape(keyword) + r"\b", text):
            return True
    return False


@main.post("/api/chat")
@limiter.limit("20 per minute")
def chat():
    """Asistente del storefront basado en reglas (sin IA externa).

    Recibe {"message": "..."} y responde JSON con:
    - reply: texto de respuesta
    - suggestions: sugerencias para el usuario

    Funciona localmente porque no depende de servicios externos.
    """
    # Lee JSON de forma tolerante; si falla usa dict vacío.
    payload = request.get_json(silent=True) or {}
    message = str(payload.get("message", "")).strip()

    # Si el mensaje viene vacío, responde con ayuda básica.
    if not message:
        return jsonify({
            "reply": "Escribí algo y te ayudo.",
            "suggestions": ["Ver catálogo", "Buscar un artículo", "Ayuda"],
        }), 200

    low = message.lower()

    # --- Saludo ---
    greeting_keywords = ("hola", "buenos", "buenas", "hey", "hi", "qué tal", "que tal")
    if any(re.search(r"\b" + re.escape(word) + r"\b", low) for word in greeting_keywords):
        return jsonify({
            "reply": "¡Hola! Soy el asistente de Lúmen. Puedo ayudarte a buscar productos, consultar stock y precios, y guiarte en tu compra. ¿En qué te ayudo?",
            "suggestions": ["Ver catálogo", "Buscar un artículo", "Consultar stock"],
        }), 200

    # --- Ayuda / capacidades ---
    if _match_any(low, ("ayuda", "qué podés", "que podes", "opciones", "qué hacés", "que haces", "qué sabés", "que sabes")):
        return jsonify({
            "reply": "Puedo ayudarte con:\n• Buscar productos por nombre\n• Consultar stock y precios\n• Listar categorías\n• Guiarte en el checkout\n\nProbá escribir \"busco cuaderno\" o \"precio de la mochila\".",
            "suggestions": ["Ver catálogo", "Buscar un artículo", "Consultar stock"],
        }), 200

    # --- Identidad del bot ---
    if _match_any(low, ("quién sos", "quien sos", "qué sos", "que sos", "tu nombre", "quién eres")):
        return jsonify({
            "reply": "Soy el asistente virtual de Lúmen, la librería y papelería técnica. Estoy acá para ayudarte a encontrar lo que necesitás.",
            "suggestions": ["Ver catálogo", "Buscar un artículo"],
        }), 200

    # --- Categorías ---
    if _match_any(low, ("categoría", "categoria", "categorías", "categorias", "qué venden", "que venden", "qué tienen", "que tienen", "secciones")):
        categories = db.session.execute(
            db.select(Product.category, Product.category_label).distinct()
        ).all()
        lines = [f"• {label}" for _, label in categories]
        return jsonify({
            "reply": "Tenemos estas categorías:\n" + "\n".join(lines) + "\n\n¿Querés ver productos de alguna?",
            "suggestions": [label for _, label in categories],
        }), 200

    # --- Catálogo completo ---
    if _match_any(low, ("catálogo", "catalogo", "productos", "listar", "mostrar todo", "ver todo", "qué hay", "que hay")):
        products = db.session.scalars(db.select(Product).order_by(Product.id)).all()
        lines = [f"• {product.title} — ${float(product.price):.2f} ({product.stock} en stock)" for product in products]
        return jsonify({
            "reply": "Nuestro catálogo:\n" + "\n".join(lines),
            "suggestions": ["Buscar un artículo", "Consultar stock"],
        }), 200

    # --- Consulta de stock ---
    if _match_any(low, ("stock", "disponibilidad", "disponible", "hay stock", "quedan", "agotado")):
        product = _find_product(low)
        if product is not None:
            if product.stock > 0:
                reply = f"\"{product.title}\" tiene {product.stock} unidades disponibles."
            else:
                reply = f"\"{product.title}\" está agotado por el momento."
            return jsonify({"reply": reply, "suggestions": ["Ver precio", "Buscar otro"]}), 200

        # Si no se detectó producto específico, lista stock general.
        products = db.session.scalars(db.select(Product).order_by(Product.id)).all()
        lines = [f"• {product.title}: {product.stock} en stock" for product in products]
        return jsonify({
            "reply": "Stock actual:\n" + "\n".join(lines),
            "suggestions": ["Buscar un artículo"],
        }), 200

    # --- Consulta de precio ---
    if _match_any(low, ("precio", "cuánto", "cuanto", "cuesta", "vale", "costo", "cuánto sale")):
        product = _find_product(low)
        if product is not None:
            return jsonify({
                "reply": f"\"{product.title}\" cuesta ${float(product.price):.2f}.",
                "suggestions": ["Consultar stock", "Agregar al carrito"],
            }), 200

        # Si no se detectó producto específico, lista precios generales.
        products = db.session.scalars(db.select(Product).order_by(Product.id)).all()
        lines = [f"• {product.title}: ${float(product.price):.2f}" for product in products]
        return jsonify({
            "reply": "Precios:\n" + "\n".join(lines),
            "suggestions": ["Buscar un artículo"],
        }), 200

    # --- Búsqueda de producto por texto libre ---
    if _match_any(low, ("busco", "buscar", "tienen", "hay", "necesito", "quiero", "dame")):
        product = _find_product(low)
        if product is not None:
            return jsonify({
                "reply": f"Encontré: \"{product.title}\" — ${float(product.price):.2f}, {product.stock} en stock.\n{product.description}",
                "suggestions": ["Consultar stock", "Ver precio"],
            }), 200

        # Búsqueda fallback directa en DB por título/descripción.
        results = db.session.scalars(
            db.select(Product).where(
                Product.title.ilike(f"%{message}%") | Product.description.ilike(f"%{message}%")
            )
        ).all()
        if results:
            lines = [f"• {product.title} — ${float(product.price):.2f}" for product in results]
            return jsonify({
                "reply": "Encontré estos artículos:\n" + "\n".join(lines),
                "suggestions": ["Ver detalles"],
            }), 200

        return jsonify({
            "reply": f"No encontré artículos relacionados con \"{message}\". Probá con otra palabra o mirá el catálogo completo.",
            "suggestions": ["Ver catálogo", "Ayuda"],
        }), 200

    # --- Ayuda de compra/checkout ---
    if _match_any(low, ("comprar", "checkout", "finalizar", "pagar", "compra", "pedido")):
        return jsonify({
            "reply": "Para finalizar tu compra, agregá los productos al carrito con \"Agregar\" y hacé clic en \"Finalizar Compra\" en el carrito lateral. Se genera un número de pedido y se descuenta el stock automáticamente.",
            "suggestions": ["Ver catálogo", "Buscar un artículo"],
        }), 200

    # --- Ayuda sobre carrito ---
    if _match_any(low, ("carrito", "mi carrito", "total")):
        return jsonify({
            "reply": "Tu carrito está en el panel lateral (ícono del carrito, arriba a la derecha). Ahí podés ver los productos, ajustar cantidades y finalizar la compra. El subtotal incluye IVA del 21%.",
            "suggestions": ["Ver catálogo", "Finalizar compra"],
        }), 200

    # --- Fallback cuando no entiende la intención ---
    return jsonify({
        "reply": "No entendí bien. Podés preguntarme por productos, stock, precios o categorías. Escribí \"ayuda\" para ver las opciones.",
        "suggestions": ["Ver catálogo", "Ayuda", "Buscar un artículo"],
    }), 200


def _allowed_file(filename, mimetype):
    """Valida que el archivo subido sea multimedia permitido."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    mime_ok = any((mimetype or "").startswith(prefix) for prefix in ALLOWED_MIME_PREFIXES)
    return ext in ALLOWED_EXTENSIONS and mime_ok


@main.post("/api/submissions")
@limiter.limit("10 per minute")
def create_submission():
    """Recibe un formulario con archivo multimedia y lo guarda en backend.

    Espera multipart/form-data con:
    - name, email, message, client_id
    - attachment (archivo)
    """
    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip()
    message = (request.form.get("message") or "").strip()
    client_id = (request.form.get("client_id") or "").strip() or "anon"
    attachment = request.files.get("attachment")

    if not name or not email or not message:
        return jsonify({"error": "name, email y message son obligatorios"}), 400
    if attachment is None or not attachment.filename:
        return jsonify({"error": "El archivo adjunto es obligatorio"}), 400

    filename = secure_filename(attachment.filename)
    if not filename or not _allowed_file(filename, attachment.mimetype):
        return jsonify({"error": "Tipo de archivo no permitido. Usá imagen, audio o video."}), 400

    # Genera nombre único para evitar colisiones y path traversal.
    ext = filename.rsplit(".", 1)[-1].lower()
    stored_name = f"{uuid4().hex}.{ext}"
    upload_folder = current_app.config["UPLOAD_FOLDER"]
    os.makedirs(upload_folder, exist_ok=True)
    save_path = os.path.join(upload_folder, stored_name)
    attachment.save(save_path)

    submission = Submission(
        client_id=client_id[:64],
        name=name[:120],
        email=email[:120],
        message=message,
        attachment_name=filename[:255],
        stored_name=stored_name,
        attachment_mimetype=(attachment.mimetype or "")[:120],
    )
    db.session.add(submission)
    db.session.commit()

    return jsonify(submission.to_dict()), 201


@main.get("/api/submissions")
def list_submissions():
    """Devuelve historial de envíos para un client_id."""
    client_id = (request.args.get("client_id") or "").strip()
    if not client_id:
        return jsonify({"error": "client_id es requerido"}), 400

    rows = db.session.scalars(
        db.select(Submission)
        .where(Submission.client_id == client_id)
        .order_by(Submission.created_at.desc(), Submission.id.desc())
    ).all()
    return jsonify({
        "submissions": [row.to_dict() for row in rows],
        "count": len(rows),
    })


@main.get("/uploads/<path:filename>")
def serve_upload(filename):
    """Sirve archivos multimedia guardados en backend."""
    upload_folder = current_app.config["UPLOAD_FOLDER"]
    return send_from_directory(upload_folder, filename)


# --- Reconocimiento de voz local (backend, Vosk) ---

_vosk_model = None


def _get_vosk_model():
    """Carga el modelo de Vosk una sola vez (lazy)."""
    global _vosk_model
    if _vosk_model is not None:
        return _vosk_model

    model_path = current_app.config.get("VOSK_MODEL_PATH")
    if not model_path or not os.path.isdir(model_path):
        return None

    from vosk import Model

    _vosk_model = Model(model_path)
    return _vosk_model


@main.post("/api/speech-to-text")
@limiter.limit("20 per minute")
def speech_to_text():
    """Transcribe audio enviado por el frontend usando Vosk en el backend.

    Espera multipart/form-data con campo "audio".
    Devuelve JSON: {"text": "..."}.
    """
    audio = request.files.get("audio")
    if audio is None or not audio.filename:
        return jsonify({"error": "Falta el archivo de audio"}), 400

    model = _get_vosk_model()
    if model is None:
        return jsonify({
            "error": "Modelo de voz no disponible en el servidor. Configurá VOSK_MODEL_PATH."
        }), 503

    # Guardar audio recibido a archivo temporal.
    suffix = os.path.splitext(audio.filename)[1] or ".webm"
    tmp_in = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp_wav = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    try:
        audio.save(tmp_in.name)
        tmp_in.close()
        tmp_wav.close()

        # Convertir a WAV mono 16kHz (formato que espera Vosk).
        cmd = [
            "ffmpeg", "-y", "-i", tmp_in.name,
            "-ac", "1", "-ar", "16000", "-f", "wav", tmp_wav.name,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            return jsonify({"error": "No se pudo procesar el audio"}), 400

        from vosk import KaldiRecognizer

        recognizer = KaldiRecognizer(model, 16000)
        parts = []
        with wave.open(tmp_wav.name, "rb") as wf:
            while True:
                data = wf.readframes(4000)
                if len(data) == 0:
                    break
                if recognizer.AcceptWaveform(data):
                    result = json.loads(recognizer.Result())
                    text = (result.get("text") or "").strip()
                    if text:
                        parts.append(text)
            final = json.loads(recognizer.FinalResult())
            text = (final.get("text") or "").strip()
            if text:
                parts.append(text)

        transcript = " ".join(parts).strip()
        return jsonify({"text": transcript})
    finally:
        for path in (tmp_in.name, tmp_wav.name):
            try:
                os.unlink(path)
            except OSError:
                pass
