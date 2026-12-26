import os
import re
import urllib.parse
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
import backend.config

def normalize_database_url(url: str) -> str:
    """
    Normalizes PostgreSQL connection strings:
    - Replaces postgresql:// or postgres:// with postgresql+psycopg:// (for psycopg v3)
    - Strips documentation brackets around passwords: [PASSWORD] -> PASSWORD
    - URL-encodes special characters in passwords (e.g., @ -> %40)
    """
    if not url:
        return "sqlite:///./database/vayora.db"
    
    url = url.strip()
    
    # 1. Standardize scheme for SQLAlchemy + psycopg 3
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    elif url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
        
    # 2. Extract and sanitize credentials
    if "://" in url and "@" in url:
        scheme_part, rest = url.split("://", 1)
        last_at_index = rest.rfind("@")
        creds_part = rest[:last_at_index]
        host_part = rest[last_at_index + 1:]
        
        if ":" in creds_part:
            user_part, pwd_part = creds_part.split(":", 1)
            # Remove brackets if user entered [PASSWORD]
            if pwd_part.startswith("[") and pwd_part.endswith("]"):
                pwd_part = pwd_part[1:-1]
            # URL-encode if unencoded @ present
            if "@" in pwd_part and "%40" not in pwd_part:
                pwd_part = urllib.parse.quote(pwd_part, safe="")
            url = f"{scheme_part}://{user_part}:{pwd_part}@{host_part}"
            
    return url

RAW_DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./database/vayora.db")
DATABASE_URL = normalize_database_url(RAW_DATABASE_URL)

connect_args = {}
# For SQLite, ensure directory exists (use writable /tmp in serverless/Vercel)
if DATABASE_URL.startswith("sqlite"):
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        DATABASE_URL = "sqlite:////tmp/vayora.db"
    db_path = DATABASE_URL.replace("sqlite:///", "")
    db_dir = os.path.dirname(db_path)
    if db_dir and not os.path.exists(db_dir):
        try:
            os.makedirs(db_dir, exist_ok=True)
        except OSError:
            pass
    connect_args = {"check_same_thread": False}
    engine_kwargs = {"connect_args": connect_args}
else:
    # PostgreSQL engine: use lightweight persistent pool on serverless (Vercel) to reuse warm connections
    is_serverless = os.getenv("VERCEL") == "1" or bool(os.getenv("VERCEL_ENV"))
    if is_serverless:
        engine_kwargs = {
            "connect_args": {
                "connect_timeout": 5,
                "prepare_threshold": None,
            },
            "pool_size": 2,
            "max_overflow": 4,
            "pool_recycle": 300,
            "pool_pre_ping": False,
        }
    else:
        engine_kwargs = {
            "connect_args": {
                "connect_timeout": 10,
                "prepare_threshold": None,
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 5,
            },
            "pool_pre_ping": False,
            "pool_size": 15,
            "max_overflow": 20,
            "pool_recycle": 1800,
        }

engine = create_engine(DATABASE_URL, **engine_kwargs)

# Graceful Fallback: If configured with PostgreSQL but the server is unreachable
# (e.g. Supabase paused, network offline), automatically fall back to SQLite so the app stays up!
if not DATABASE_URL.startswith("sqlite"):
    try:
        from sqlalchemy import text
        with engine.connect() as _test_conn:
            _test_conn.execute(text("SELECT 1"))
    except Exception as _e:
        _sanitized = str(_e)
        if "@" in _sanitized:
            _sanitized = _sanitized.split("@")[-1]
        print(f"[DB Notice] PostgreSQL connection unreachable ({_sanitized}).")
        print("[DB Notice] Gracefully falling back to local SQLite database: database/vayora.db")
        
        _current_dir = os.path.dirname(os.path.abspath(__file__))
        _root_dir = os.path.dirname(_current_dir)
        _sqlite_path = os.path.join(_root_dir, "database", "vayora.db")
        
        _sqlite_url = f"sqlite:///{_sqlite_path}"
        if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
            _sqlite_url = "sqlite:////tmp/vayora.db"
        DATABASE_URL = _sqlite_url
        engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_masked_db_url() -> str:
    """Returns DATABASE_URL with credentials safely masked for logging."""
    if "@" in DATABASE_URL:
        proto_and_creds, host_and_db = DATABASE_URL.split("@", 1)
        proto = proto_and_creds.split("://")[0]
        return f"{proto}://*****:*****@{host_and_db}"
    return DATABASE_URL

def test_db_connection() -> bool:
    """Tests the database connection without exposing secrets."""
    try:
        from sqlalchemy import text
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as e:
        # Avoid printing password if exception string contains the URL
        sanitized_err = str(e)
        if "@" in sanitized_err:
            sanitized_err = sanitized_err.split("@")[-1]
        print(f"[DB Connection Warning] Database connectivity issue: {sanitized_err}")
        return False
