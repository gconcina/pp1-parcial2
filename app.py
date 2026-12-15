"""Fábrica de la aplicación Flask para la tienda Lúmen.

Este archivo es el punto de entrada principal del backend.
Se encarga de:
- crear y configurar la app Flask;
- configurar la base de datos SQLite/SQLAlchemy;
- activar la seguridad (CSRF, rate limit, headers);
- registrar el blueprint con las rutas HTTP;
- registrar comandos CLI para inicializar y sembrar la base.

Ejemplo de uso desde consola:
    flask --app app init-db   # crea las tablas
    flask --app app seed      # carga el catálogo inicial
    flask --app app run       # levanta el servidor
"""

import os
from pathlib import Path

import click
from flask import Flask
from sqlalchemy import event
from sqlalchemy.engine import Engine

# Importa la instancia compartida de SQLAlchemy y el blueprint principal.
from models import db
from routes import main
from security import init_security
from seed import seed_database

# Nombre del archivo SQLite que se guarda dentro de la carpeta instance/.
DATABASE_FILENAME = "parcial2.db"
# Nombre de la variable de entorno donde se puede definir la clave secreta.
SECRET_KEY_ENV = "SECRET_KEY"
# Clave por defecto solo para desarrollo local (en producción debe cambiarse).
DEFAULT_SECRET_KEY = "dev-secret-key-change-me"


def _enable_sqlite_foreign_keys(engine):
    """Activa la validación de claves foráneas en SQLite.

    SQLite no fuerza foreign keys por defecto. Esta función registra un
    listener sobre el evento "connect" del engine para ejecutar el PRAGMA
    en cada conexión nueva.
    """

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_connection, connection_record):  # pragma: no cover
        # Se ejecuta cada vez que SQLAlchemy abre una conexión a la base.
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            # Siempre se cierra el cursor para no dejar recursos abiertos.
            cursor.close()


def create_app(test_config=None):
    """Construye y configura la aplicación Flask.

    Parámetro:
        test_config (dict|None): configuración opcional para tests.
            Si se pasa, sobrescribe la configuración normal (por ejemplo,
            para usar una base en memoria).

    Retorna:
        Flask: la aplicación ya configurada y lista para usarse.
    """
    # instance_relative_config=True permite usar la carpeta "instance/"
    # para archivos locales como la base SQLite.
    app = Flask(__name__, instance_relative_config=True)

    # Ruta absoluta al archivo de base de datos dentro de instance/.
    database_path = Path(app.instance_path) / DATABASE_FILENAME
    upload_path = Path(app.instance_path) / "uploads"

    # Configuración base de la aplicación.
    app.config.from_mapping(
        # SECRET_KEY se usa para sesiones y protección CSRF.
        SECRET_KEY=os.environ.get(SECRET_KEY_ENV, DEFAULT_SECRET_KEY),
        # Se puede usar DATABASE_URL externa; si no, se usa SQLite local.
        SQLALCHEMY_DATABASE_URI=os.environ.get(
            "DATABASE_URL", f"sqlite:///{database_path}"
        ),
        # Se desactiva el tracking de modificaciones (consume recursos y no se usa).
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        # Carpeta donde se guardan archivos multimedia subidos por formulario.
        UPLOAD_FOLDER=os.environ.get("UPLOAD_FOLDER", str(upload_path)),
        # Límite de tamaño de upload (10 MB) para evitar abusos.
        MAX_CONTENT_LENGTH=10 * 1024 * 1024,
        # Ruta al modelo de Vosk para reconocimiento de voz local (backend).
        VOSK_MODEL_PATH=os.environ.get(
            "VOSK_MODEL_PATH",
            str(Path(app.instance_path) / "vosk-model-small-es-0.42"),
        ),
    )

    # La configuración de tests se aplica antes de init_app para poder
    # reemplazar la base de datos (por ejemplo por SQLite en memoria).
    if test_config:
        app.config.update(test_config)

    # Crea la carpeta instance/ si todavía no existe.
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    # Crea la carpeta de uploads para almacenamiento multimedia en backend.
    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)

    # Vincula la instancia de SQLAlchemy con esta app Flask.
    db.init_app(app)
    # Activa CSRF, rate limiting y cabeceras de seguridad.
    init_security(app)
    # Registra las rutas HTTP definidas en routes.py.
    app.register_blueprint(main)

    # Dentro del contexto de la app, registra el listener de foreign keys.
    with app.app_context():
        _enable_sqlite_foreign_keys(db.engine)
        # Crea tablas faltantes (útil cuando se agrega un modelo nuevo).
        db.create_all()

    # Registra comandos personalizados de Flask CLI.
    register_cli(app)

    return app


def register_cli(app):
    """Registra comandos CLI de base de datos en la aplicación."""

    @app.cli.command("init-db")
    def init_db_command():
        """Crea las tablas en la base de datos."""
        # Crea todas las tablas definidas en models.py.
        db.create_all()
        click.echo(
            f"Database initialized: {app.config['SQLALCHEMY_DATABASE_URI']}"
        )

    @app.cli.command("seed")
    def seed_command():
        """Inserta el catálogo original (operación idempotente)."""
        # seed_database() devuelve cuántos productos insertó y cuántos omitió.
        inserted, skipped = seed_database()
        click.echo(f"Seeding complete: {inserted} inserted, {skipped} skipped.")


# Instancia global usada por "flask --app app ..." y por ejecución directa.
app = create_app()
