"""Modelos SQLAlchemy de la tienda Lúmen.

Este archivo define:
- la instancia compartida `db` (Flask-SQLAlchemy);
- funciones auxiliares para manejar dinero;
- los modelos/tablas de la base: Product, Order y OrderItem.

La app, las rutas y el seed importan `db` y estos modelos desde acá.
"""

from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import Numeric
from sqlalchemy.orm import Mapped, mapped_column, relationship

# Instancia global de SQLAlchemy. Se inicializa en app.py con db.init_app(app).
db = SQLAlchemy()


def money(value):
    """Convierte un valor monetario a float JSON-safe con 2 decimales.

    Se usa para devolver precios/totales en respuestas JSON sin exponer
    objetos Decimal, que no son serializables directamente.
    """
    if value is None:
        return 0.0
    return round(float(value), 2)


class Product(db.Model):
    """Modelo de un producto del catálogo.

    Cada instancia representa una fila en la tabla "products".
    """

    # Nombre real de la tabla en SQLite.
    __tablename__ = "products"

    # Clave primaria autoincremental.
    id: Mapped[int] = mapped_column(primary_key=True)
    # SKU único del producto (ej: "p1"). index=True acelera búsquedas.
    sku: Mapped[str] = mapped_column(db.String(32), unique=True, index=True)
    # Nombre visible del producto.
    title: Mapped[str] = mapped_column(db.String(120))
    # Slug de categoría usado para filtrar (ej: "cuadernos").
    category: Mapped[str] = mapped_column(db.String(32), index=True)
    # Nombre legible de la categoría para mostrar en la UI.
    category_label: Mapped[str] = mapped_column(db.String(64))
    # Precio unitario. Numeric(10,2) evita errores típicos de float en dinero.
    price: Mapped[float] = mapped_column(Numeric(10, 2))
    # Stock disponible actual.
    stock: Mapped[int] = mapped_column(default=0)
    # Descripción del producto.
    description: Mapped[str] = mapped_column(db.Text)
    # URL de la imagen.
    image: Mapped[str] = mapped_column(db.String(500))

    # Relación 1:N con OrderItem. Un producto puede aparecer en muchas líneas.
    # cascade elimina ítems huérfanos si se manipula la relación.
    order_items: Mapped[list["OrderItem"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )

    def to_dict(self):
        """Devuelve una representación JSON-safe del producto."""
        return {
            "id": self.id,
            "sku": self.sku,
            "title": self.title,
            "category": self.category,
            "category_label": self.category_label,
            # money() convierte Decimal/valor numérico a float redondeado.
            "price": money(self.price),
            "stock": self.stock,
            "description": self.description,
            "image": self.image,
        }


class Order(db.Model):
    """Modelo de un pedido confirmado.

    Guarda el número público del pedido y los totales calculados en el servidor.
    """

    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Número público único (ej: LUM-12345). unique evita duplicados.
    order_number: Mapped[str] = mapped_column(db.String(16), unique=True, index=True)
    # Fecha/hora de creación en UTC.
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(timezone.utc)
    )
    # Totales monetarios calculados por el backend.
    subtotal: Mapped[float] = mapped_column(Numeric(10, 2))
    tax: Mapped[float] = mapped_column(Numeric(10, 2))
    total: Mapped[float] = mapped_column(Numeric(10, 2))

    # Relación 1:N con OrderItem. Al borrar una orden se borran sus ítems.
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )

    def to_dict(self, include_created_at=False):
        """Devuelve una representación JSON-safe del pedido.

        include_created_at=False por defecto para mantener el contrato simple
        en checkout; el endpoint de consulta de pedido puede pedir la fecha.
        """
        payload = {
            "order_number": self.order_number,
            "subtotal": money(self.subtotal),
            "tax": money(self.tax),
            "total": money(self.total),
            # Convierte cada OrderItem a dict usando su propio to_dict().
            "items": [item.to_dict() for item in self.items],
        }
        if include_created_at and self.created_at is not None:
            # Se exporta en formato ISO 8601, fácil de consumir por clientes.
            payload["created_at"] = self.created_at.isoformat()
        return payload


class OrderItem(db.Model):
    """Modelo de una línea dentro de un pedido.

    Guarda una "foto" del producto comprado (título y precio unitario) para
    conservar el historial aunque el producto cambie después.
    """

    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    # FK a la orden. db.ForeignKey enlaza a orders.id a nivel SQL.
    order_id: Mapped[int] = mapped_column(db.ForeignKey("orders.id"), index=True)
    # FK al producto original. Sirve como referencia histórica.
    product_id: Mapped[int] = mapped_column(db.ForeignKey("products.id"), index=True)
    # Copia del título al momento de comprar.
    title: Mapped[str] = mapped_column(db.String(120))
    # Precio unitario al momento de comprar.
    unit_price: Mapped[float] = mapped_column(Numeric(10, 2))
    # Cantidad comprada.
    quantity: Mapped[int]
    # Total de la línea = unit_price * quantity (redondeado por backend).
    line_total: Mapped[float] = mapped_column(Numeric(10, 2))

    # Relaciones inversas hacia Order y Product.
    order: Mapped["Order"] = relationship(back_populates="items")
    product: Mapped["Product"] = relationship(back_populates="order_items")

    def to_dict(self):
        """Devuelve una representación JSON-safe de la línea de pedido."""
        return {
            "product_id": self.product_id,
            "title": self.title,
            "unit_price": money(self.unit_price),
            "quantity": self.quantity,
            "line_total": money(self.line_total),
        }

class Submission(db.Model):
    """Modelo de envío/consulta con archivo adjunto multimedia.

    Se usa para cumplir: formulario con input file, almacenamiento multimedia
    en backend y base para historial de envíos.
    """

    __tablename__ = "submissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Identificador de cliente generado en frontend para agrupar historial.
    client_id: Mapped[str] = mapped_column(db.String(64), index=True)
    name: Mapped[str] = mapped_column(db.String(120))
    email: Mapped[str] = mapped_column(db.String(120))
    message: Mapped[str] = mapped_column(db.Text)
    # Nombre original del archivo subido.
    attachment_name: Mapped[str] = mapped_column(db.String(255))
    # Nombre seguro guardado en disco (evita colisiones/path traversal).
    stored_name: Mapped[str] = mapped_column(db.String(255))
    # Tipo MIME reportado por el upload.
    attachment_mimetype: Mapped[str] = mapped_column(db.String(120))
    created_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        """Representación JSON-safe del envío."""
        return {
            "id": self.id,
            "client_id": self.client_id,
            "name": self.name,
            "email": self.email,
            "message": self.message,
            "attachment_name": self.attachment_name,
            "attachment_url": f"/uploads/{self.stored_name}",
            "attachment_mimetype": self.attachment_mimetype,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
