"""Budget System - FastAPI Main Application - UPDATED"""
from fastapi import FastAPI, Depends, HTTPException, status, Query, UploadFile, File, Form, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, extract, or_, text
from datetime import datetime, timedelta, date
from jose import JWTError, jwt
from typing import List, Optional
import math
import json
import re
import os
import uuid
import glob
import calendar
import time as _time
from pydantic import BaseModel, AfterValidator
from typing import Annotated
import bcrypt
from decimal import Decimal

from config import settings
from database import Base, engine, get_db
from models import User, Category, SplitProfile, SplitProfileUser, Expense, ExpenseSplit, DeviceToken, Target, RecurringExpense, PaymentMethod, Income, PluggyAccount, IrTaxRate, SelicDaily, Investment, InvestmentWithdrawal
from expense_service import ExpenseService
from firebase_service import FirebaseService
import investment_service

# Create tables
Base.metadata.create_all(bind=engine)

# NOTA: Schema gerenciado via migrações manuais. Ver README para histórico de migrações.

# Safe column migrations (ignored if column already exists)
def _safe_add_column(sql: str):
    from sqlalchemy import text
    from database import SessionLocal
    db = SessionLocal()
    try:
        db.execute(text(sql))
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()

_safe_add_column("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS is_recurring BOOLEAN DEFAULT FALSE")
_safe_add_column("ALTER TABLE recurring_expenses ADD COLUMN IF NOT EXISTS interval NUMERIC(4,2) NOT NULL DEFAULT 0")
_safe_add_column("ALTER TABLE payment_methods ADD COLUMN IF NOT EXISTS is_closed BOOLEAN NOT NULL DEFAULT FALSE")
_safe_add_column("ALTER TABLE payment_methods ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE")
_safe_add_column("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS pluggy_transaction_id VARCHAR(36)")
_safe_add_column("ALTER TABLE incomes ADD COLUMN IF NOT EXISTS pluggy_transaction_id VARCHAR(36)")
_safe_add_column("CREATE INDEX IF NOT EXISTS idx_expenses_created_by ON expenses (created_by_user_id)")
_safe_add_column("CREATE INDEX IF NOT EXISTS idx_expenses_payment_method ON expenses (payment_method_id)")
_safe_add_column("CREATE INDEX IF NOT EXISTS idx_recurring_created_by ON recurring_expenses (created_by_user_id)")
_safe_add_column('CREATE INDEX IF NOT EXISTS idx_ipca_d1 ON ipca ("D1C", "D1N")')
_safe_add_column('CREATE INDEX IF NOT EXISTS idx_ipca_d3 ON ipca ("D3C")')
_safe_add_column('CREATE INDEX IF NOT EXISTS idx_ipca_d4 ON ipca ("D4C", "D4N")')
_safe_add_column(investment_service.IR_SEED_SQL)
_safe_add_column("ALTER TABLE investment_withdrawals DROP COLUMN IF EXISTS is_net")
_safe_add_column("ALTER TABLE investment_withdrawals DROP COLUMN IF EXISTS investment_id")
_safe_add_column("ALTER TABLE investments ADD COLUMN IF NOT EXISTS maturity_date DATE")
# Ícones da galeria (hgi:NomeDoIcone) não cabem em VARCHAR(10)
for _t in ("users", "split_profiles", "targets"):
    _safe_add_column(f"ALTER TABLE {_t} ALTER COLUMN emoji TYPE VARCHAR(64)")

# ── TTL cache em memória (invalida por prefixo) ──────────────────────────────
_ttl_cache: dict = {}

def _cache_get(key: str, ttl_seconds: int):
    entry = _ttl_cache.get(key)
    if entry and (_time.time() - entry[0]) < ttl_seconds:
        return entry[1]
    return None

def _cache_set(key: str, value):
    _ttl_cache[key] = (_time.time(), value)
    return value

def _cache_invalidate(*prefixes: str):
    for k in list(_ttl_cache.keys()):
        if any(k.startswith(p) for p in prefixes):
            _ttl_cache.pop(k, None)

# Seed: cria usuário admin padrão e carrega dados iniciais se o banco estiver vazio
def run_seeds():
    import os
    import io
    import psycopg2
    from database import SessionLocal
    from sqlalchemy import text

    db = SessionLocal()
    try:
        # Admin padrão
        if db.query(User).count() == 0:
            password_hash = bcrypt.hashpw("admin".encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            admin = User(name="Admin", email="admin@admin.com", password_hash=password_hash, is_admin=True, is_active=True)
            db.add(admin)
            db.commit()
            print("✅ Usuário admin padrão criado (email: admin@admin.com, senha: admin)")

        # Dados iniciais (categories, ipca) via psycopg2
        seed_file = os.path.join(os.path.dirname(__file__), "seeds", "initial_data.sql")
        if os.path.exists(seed_file) and db.execute(text("SELECT COUNT(*) FROM categories")).scalar() == 0:
            db_url = os.environ.get("DATABASE_URL", "")
            conn = psycopg2.connect(db_url)
            conn.autocommit = True
            cur = conn.cursor()

            # Cria tabela ipca se não existir
            cur.execute("""
                CREATE TABLE IF NOT EXISTS public.ipca (
                    "NC" integer, "NN" text, "MC" integer, "MN" text,
                    "V" numeric(12,2), "D1C" integer, "D1N" text,
                    "D2C" integer, "D2N" text, "D3C" integer, "D3N" text,
                    "D4C" integer, "D4N" text,
                    sidra_row_hash text NOT NULL,
                    ingested_at timestamp without time zone DEFAULT now() NOT NULL
                )
            """)
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS ipca_rowhash_uidx ON public.ipca (sidra_row_hash)")

            # Parseia blocos COPY do dump e executa via copy_expert
            with open(seed_file, "r", encoding="utf-8") as f:
                lines = f.readlines()

            i = 0
            while i < len(lines):
                line = lines[i]
                if line.startswith("COPY ") and "FROM stdin" in line:
                    copy_header = line.strip()
                    i += 1
                    data_lines = []
                    while i < len(lines) and lines[i].rstrip("\n") != "\\.":
                        data_lines.append(lines[i])
                        i += 1
                    data = "".join(data_lines)
                    cur.copy_expert(copy_header, io.StringIO(data))
                elif line.startswith("SELECT setval("):
                    cur.execute(line.strip())
                i += 1

            cur.close()
            conn.close()
            print("✅ Dados iniciais carregados (categories/ipca)")
    except Exception as e:
        import traceback
        print(f"⚠️ Erro no seed inicial: {e}")
        traceback.print_exc()
    finally:
        db.close()

run_seeds()

# Initialize Firebase Admin SDK
try:
    firebase_creds = os.environ.get("FIREBASE_CREDENTIALS_PATH", "/app/firebase-credentials.json")
    FirebaseService.initialize(firebase_creds)
    print("✅ Firebase Admin SDK inicializado com sucesso")
except Exception as e:
    print(f"⚠️ Firebase não inicializado: {e}")

# ── Ícones escolhidos pelo usuário: emoji ou "hgi:NomeDoIcone" (galeria Hugeicons) ──
_HGI_RE = re.compile(r"^hgi:[A-Za-z0-9]{1,58}$")

def _check_icon(v):
    if v is None:
        return v
    v = v.strip()
    if v.startswith("hgi:"):
        if not _HGI_RE.match(v):
            raise ValueError("ícone inválido")
        return v
    if len(v) > 16 or any(c in v for c in '<>"&'):
        raise ValueError("emoji inválido")
    return v

IconStr = Annotated[str, AfterValidator(_check_icon)]

def text_icon(v) -> str:
    """Versão em texto puro (push, Excel): ícones da galeria não têm representação textual."""
    return '' if not v or str(v).startswith("hgi:") else v

# Initialize app
app = FastAPI(title=settings.APP_NAME, version=settings.APP_VERSION)

# Servir ícones como arquivos estáticos
_ICONS_DIR = "/app/icons"
os.makedirs(f"{_ICONS_DIR}/library", exist_ok=True)
app.mount("/icons", StaticFiles(directory=_ICONS_DIR), name="icons")


def _migrate_library_png_to_svg():
    """Logos da galeria que viraram SVG: aponta os métodos de pagamento salvos com o
    .png antigo (que não existe mais na imagem) para o .svg de mesmo nome."""
    from sqlalchemy import text
    from database import SessionLocal
    lib = f"{_ICONS_DIR}/library"
    names = [f[:-4] for f in os.listdir(lib)
             if f.endswith(".svg") and not os.path.exists(f"{lib}/{f[:-4]}.png")]
    if not names:
        return
    db = SessionLocal()
    try:
        for n in names:
            db.execute(text("UPDATE payment_methods SET icon_path = :new WHERE icon_path = :old"),
                       {"new": f"/icons/library/{n}.svg", "old": f"/icons/library/{n}.png"})
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


_migrate_library_png_to_svg()

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_PREFIX}/auth/login")

# ============================================================================
# PYDANTIC MODELS
# ============================================================================

class CategoryCreate(BaseModel):
    name: str
    description: Optional[str] = None
    icon: Optional[IconStr] = None
    color: str = "#999999"
    ipca_category_code: Optional[int] = None
    ipca_category_name: Optional[str] = None

class ProfileUserCreate(BaseModel):
    user_id: int
    percentage: float

class ProfileCreate(BaseModel):
    name: str
    description: Optional[str] = ""
    emoji: Optional[IconStr] = "⚖️"
    users: List[ProfileUserCreate]
    from_month: Optional[str] = None  # YYYY-MM: se informado, recalcula splits a partir deste mês

class PaymentMethodCreate(BaseModel):
    description: str
    color: Optional[str] = None
    is_card: bool = False
    icon_path: Optional[str] = None
    due_day: Optional[int] = None

class PaymentMethodReorder(BaseModel):
    payment_method_ids: List[int]

class ExpenseCreate(BaseModel):
    description: str
    total_amount: float
    category_id: int
    split_profile_id: int
    paid_by_user_id: int
    expense_date: str
    installments: int = 1
    notes: Optional[str] = None
    payment_method_id: Optional[int] = None

class RecurringExpenseCreate(BaseModel):
    description: str
    total_amount: float
    category_id: int
    split_profile_id: int
    paid_by_user_id: int
    payment_method_id: Optional[int] = None
    notes: Optional[str] = None
    insert_day: Optional[int] = 1
    interval: Optional[float] = 0.0

class UserUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    color: Optional[str] = None
    is_admin: Optional[bool] = None
    emoji: Optional[IconStr] = None
    preferred_payment_method: Optional[int] = None
    preferred_balance_method: Optional[int] = None
    preferred_ipca_location: Optional[int] = None
    preferred_split_profile_id: Optional[int] = None
    hidden_category_ids: Optional[List[int]] = None

class CategoryReorder(BaseModel):
    category_ids: List[int]

class DeviceTokenCreate(BaseModel):
    token: str


class NotificationPreferencesUpdate(BaseModel):
    notify_new_expense: bool = True
    notify_edit_expense: bool = False
    notify_delete_expense: bool = False
    notify_reminders: bool = True
    reminder_time: str = "09:00"

class TargetCreate(BaseModel):
    name: str = "Meu Target"
    emoji: IconStr = "🎯"
    monthly_amount: float
    category_ids: List[int] = []
    payment_methods: List[int] = []  # [] = todos os métodos; lista de IDs de payment_methods
    display_mode: str = "daily"   # 'daily' | 'ticket'
    ticket_months: int = 6

class IncomeCreate(BaseModel):
    description: str
    amount: float
    income_date: str
    notes: Optional[str] = None
    user_id: int

class IncomeUpdate(BaseModel):
    description: Optional[str] = None
    amount: Optional[float] = None
    income_date: Optional[str] = None
    notes: Optional[str] = None
    user_id: Optional[int] = None

# ============================================================================
# AUTH FUNCTIONS
# ============================================================================

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))

def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise HTTPException(status_code=401, detail="Invalid credentials")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    # PK lookup is O(1); fall back to email scan if user_id missing or stale
    user_id = payload.get("user_id")
    user = db.get(User, user_id) if user_id else None
    if user is None or user.email != email:
        user = db.query(User).filter(User.email == email).first()
    if user is None:
        raise HTTPException(status_code=401, detail="User not found")

    return user

def require_admin(current_user: User = Depends(get_current_user)):
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user

def visible_expense_ids_subquery(db: Session, current_user: User):
    """
    Retorna subquery com IDs das expenses visíveis para o current_user.
    Todos os usuários (incluindo admins) veem apenas despesas onde:
      - são quem pagou (paid_by_user_id), OU
      - fazem parte do perfil de split da despesa (via SplitProfileUser)
    """
    user_profile_ids = db.query(SplitProfileUser.profile_id).filter(
        SplitProfileUser.user_id == current_user.id
    ).subquery()
    return db.query(Expense.id).filter(
        or_(
            Expense.paid_by_user_id == current_user.id,
            Expense.split_profile_id.in_(user_profile_ids)
        )
    ).subquery()


def _ensure_expense_visible(db: Session, expense_id: int, current_user: User) -> "Expense":
    """Carrega a expense e valida que o current_user pode vê-la (mesma regra dos GETs).
    404 se não existe, 403 se não é o pagador nem membro do perfil de split."""
    expense = db.query(Expense).filter(Expense.id == expense_id).first()
    if not expense:
        raise HTTPException(status_code=404, detail="Expense not found")
    if expense.paid_by_user_id != current_user.id:
        is_member = db.query(SplitProfileUser.id).filter(
            SplitProfileUser.profile_id == expense.split_profile_id,
            SplitProfileUser.user_id == current_user.id,
        ).first() is not None
        if not is_member:
            raise HTTPException(status_code=403, detail="Not allowed")
    return expense


def _expense_pm_fields(e: "Expense") -> dict:
    pm = e.payment_method_rel
    return {
        "payment_method_id": e.payment_method_id,
        "payment_method_description": pm.description if pm else None,
        "payment_method_icon": pm.icon_path if pm else None,
        "payment_method_color": pm.color if pm else None,
        "payment_method_is_card": pm.is_card if pm else False,
    }


def _month_date_range(year: int, mon: int):
    """Retorna (start_date, end_date) para um mês, compatível com índice B-tree em due_date."""
    start = date(year, mon, 1)
    end = date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1)
    return start, end


# ============================================================================
# HEALTH & ROOT
# ============================================================================

@app.get("/health")
def health():
    return {"status": "healthy", "app": settings.APP_NAME}

@app.get("/")
def root():
    return {"app": settings.APP_NAME, "version": settings.APP_VERSION, "docs": "/docs"}

# ============================================================================
# AUTH ENDPOINTS
# ============================================================================

@app.post(f"{settings.API_V1_PREFIX}/auth/login")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    """Login with email and password"""
    user = db.query(User).filter(User.email == form_data.username).first()
    
    if not user or not verify_password(form_data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    
    if not user.is_active:
        raise HTTPException(status_code=403, detail="User inactive")
    
    access_token = create_access_token(data={"sub": user.email, "user_id": user.id})
    
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "is_admin": user.is_admin,
            "preferred_payment_method": user.preferred_payment_method,
            "preferred_balance_method": user.preferred_balance_method,
            "preferred_ipca_location": user.preferred_ipca_location or 1,
            "preferred_split_profile_id": user.preferred_split_profile_id,
            "hidden_category_ids": json.loads(user.hidden_category_ids or '[]')
        }
    }

@app.get(f"{settings.API_V1_PREFIX}/auth/me")
def get_me(current_user: User = Depends(get_current_user)):
    """Get current user info"""
    return {
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "is_admin": current_user.is_admin,
        "is_active": current_user.is_active,
        "preferred_payment_method": current_user.preferred_payment_method,
        "preferred_balance_method": current_user.preferred_balance_method,
        "preferred_ipca_location": current_user.preferred_ipca_location or 1,
        "preferred_split_profile_id": current_user.preferred_split_profile_id,
        "hidden_category_ids": json.loads(current_user.hidden_category_ids or '[]')
    }

# ============================================================================
# DEVICE TOKEN ENDPOINTS (Firebase Cloud Messaging)
# ============================================================================

@app.post(f"{settings.API_V1_PREFIX}/device-tokens")
def register_device_token(
    data: DeviceTokenCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Registrar token FCM de um dispositivo"""
    try:
        # Verificar se token já existe para este usuário
        existing = db.query(DeviceToken).filter(
            DeviceToken.user_id == current_user.id,
            DeviceToken.token == data.token
        ).first()
        
        if existing:
            # Atualizar timestamp
            existing.updated_at = func.now()
            db.commit()
            return {"message": "Token atualizado", "token_id": existing.id}
        
        # Criar novo token
        device_token = DeviceToken(
            user_id=current_user.id,
            token=data.token,
            device_info=None
        )
        
        db.add(device_token)
        db.commit()
        db.refresh(device_token)
        
        return {"message": "Token registrado", "token_id": device_token.id}
        
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))

# ============================================================================
# USER ENDPOINTS - COM UPDATE
# ============================================================================

@app.get(f"{settings.API_V1_PREFIX}/users")
def list_users(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """List all active users ordered by display_order"""
    users = db.query(User).filter(User.is_active == True).order_by(User.display_order).all()
    return [{
        "id": u.id, "name": u.name, "email": u.email,
        "color": u.color or '#3B82F6', "emoji": u.emoji or '👤',
        "display_order": u.display_order or 0, "is_admin": u.is_admin,
        "preferred_payment_method": u.preferred_payment_method,
        "preferred_balance_method": u.preferred_balance_method,
        "preferred_ipca_location": u.preferred_ipca_location or 1,
        "preferred_split_profile_id": u.preferred_split_profile_id,
        "hidden_category_ids": json.loads(u.hidden_category_ids or '[]')
    } for u in users]

@app.post(f"{settings.API_V1_PREFIX}/users")
def create_user(
    name: str,
    email: str,
    password: str,
    color: str = '#3B82F6',
    emoji: str = '👤',
    is_admin: bool = False,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin)
):
    """Create new user (admin only)"""
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Email already registered")
    
    salt = bcrypt.gensalt()
    password_hash = bcrypt.hashpw(password.encode('utf-8'), salt).decode('utf-8')
    
    try:
        emoji = _check_icon(emoji) or '👤'
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    user = User(name=name, email=email, password_hash=password_hash, color=color, emoji=emoji, is_admin=is_admin)
    db.add(user)
    db.commit()
    db.refresh(user)
    
    return {"id": user.id, "name": user.name, "email": user.email, "color": user.color, "emoji": user.emoji}

@app.put(f"{settings.API_V1_PREFIX}/users/{{user_id}}")
def update_user(
    user_id: int,
    data: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Update user. Admin pode editar qualquer usuário. Usuário comum pode editar apenas seus próprios dados (exceto is_admin)."""
    # Verificar permissão: admin pode tudo, usuário comum só edita si mesmo
    if not current_user.is_admin and current_user.id != user_id:
        raise HTTPException(status_code=403, detail="Sem permissão para editar este usuário")
    
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    if data.name:
        user.name = data.name
    if data.email:
        existing = db.query(User).filter(User.email == data.email, User.id != user_id).first()
        if existing:
            raise HTTPException(status_code=400, detail="Email already in use")
        user.email = data.email
    if data.password:
        salt = bcrypt.gensalt()
        user.password_hash = bcrypt.hashpw(data.password.encode('utf-8'), salt).decode('utf-8')
    if data.color:
        user.color = data.color
    # is_admin só pode ser alterado por admin
    if data.is_admin is not None and current_user.is_admin:
        user.is_admin = data.is_admin
    if data.emoji:
        user.emoji = data.emoji
    if data.preferred_payment_method is not None:
        user.preferred_payment_method = data.preferred_payment_method
    if data.preferred_balance_method is not None:
        user.preferred_balance_method = data.preferred_balance_method
    if data.preferred_ipca_location is not None:
        user.preferred_ipca_location = data.preferred_ipca_location
    if data.preferred_split_profile_id is not None:
        user.preferred_split_profile_id = data.preferred_split_profile_id
    if data.hidden_category_ids is not None:
        user.hidden_category_ids = json.dumps(data.hidden_category_ids)
    # Target: qualquer usuário pode editar no próprio perfil
    
    db.commit()
    return {"message": "User updated"}

@app.post(f"{settings.API_V1_PREFIX}/users/me/toggle-category/{{category_id}}")
def toggle_category_visibility(
    category_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Toggle visibility of a category for the current user. Returns updated hidden list."""
    hidden = json.loads(current_user.hidden_category_ids or '[]')
    if category_id in hidden:
        hidden.remove(category_id)
    else:
        hidden.append(category_id)
    current_user.hidden_category_ids = json.dumps(hidden)
    db.commit()
    return {"hidden_category_ids": hidden}

@app.delete(f"{settings.API_V1_PREFIX}/users/{{user_id}}")
def delete_user(user_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Delete user (admin only) - Soft delete se tiver expense_splits, erro se estiver em perfil"""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Verificar se está em algum perfil de split ativo
    profile_users = db.query(SplitProfileUser).filter(SplitProfileUser.user_id == user_id).all()
    if profile_users:
        profile_ids = [pu.profile_id for pu in profile_users]
        active_profiles = db.query(SplitProfile).filter(
            SplitProfile.id.in_(profile_ids), 
            SplitProfile.is_active == True
        ).all()
        if active_profiles:
            names = ', '.join([p.name for p in active_profiles])
            raise HTTPException(status_code=400, detail=f"Remova o usuário dos perfis primeiro: {names}")
    
    # Soft delete se tiver qualquer referência em expenses ou splits
    has_any_ref = (
        db.query(ExpenseSplit).filter(ExpenseSplit.user_id == user_id).first() or
        db.query(Expense).filter(Expense.paid_by_user_id == user_id).first() or
        db.query(RecurringExpense).filter(RecurringExpense.paid_by_user_id == user_id).first()
    )

    if has_any_ref:
        user.is_active = False
        db.commit()
        return {"message": "User deactivated", "soft_delete": True}
    else:
        db.query(SplitProfileUser).filter(SplitProfileUser.user_id == user_id).delete()
        db.query(Expense).filter(Expense.created_by_user_id == user_id).update({"created_by_user_id": None})
        db.query(RecurringExpense).filter(RecurringExpense.created_by_user_id == user_id).update({"created_by_user_id": None})
        db.delete(user)
        db.commit()
        return {"message": "User deleted", "soft_delete": False}

@app.put(f"{settings.API_V1_PREFIX}/users/{{user_id}}/reorder")
def reorder_user(
    user_id: int, 
    data: dict, 
    db: Session = Depends(get_db), 
    _: User = Depends(require_admin)
):
    """Reorder user (admin only)"""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    user.display_order = data.get("display_order", 0)
    db.commit()
    return {"message": "User reordered successfully"}

# ============================================================================
# CATEGORY ENDPOINTS - COM UPDATE E REATIVAÇÃO
# ============================================================================

@app.get(f"{settings.API_V1_PREFIX}/categories")
def list_categories(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """List all active categories ordered by display_order (if exists) or id

    Sem cache em memória: com múltiplos workers uvicorn, a invalidação só atinge
    o worker que processou a mutação — outro worker serviria dados stale após edição.
    """
    try:
        cats = db.query(Category).filter(Category.is_active == True).order_by(Category.display_order, Category.id).all()
    except Exception:
        cats = db.query(Category).filter(Category.is_active == True).order_by(Category.id).all()
    return [{"id": c.id, "name": c.name, "description": c.description, "icon": c.icon, "color": c.color,
             "ipca_category_code": c.ipca_category_code, "ipca_category_name": c.ipca_category_name} for c in cats]

@app.get(f"{settings.API_V1_PREFIX}/ipca/categories")
def list_ipca_categories(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """List distinct D4C/D4N pairs from ipca table, ordered hierarchically by D4N prefix"""
    cached = _cache_get("ipca:categories", 21600)
    if cached is not None:
        return cached
    from sqlalchemy import text
    import re
    try:
        result = db.execute(text(
            'SELECT DISTINCT "D4C", "D4N" FROM ipca WHERE "D4C" IS NOT NULL AND "D4N" IS NOT NULL'
        )).fetchall()
        
        def sort_key(row):
            name = row[1]
            m = re.match(r'^([\d.]+)\.', name)
            if not m:
                return []  # Índice geral vai primeiro
            # Converte "1101002" em [1, 1, 101002] para ordenação hierárquica
            prefix = m.group(1)
            parts = prefix.split('.')
            # Sem ponto no prefix: é o número direto (ex: "1101002")
            # Com ponto não acontece aqui — os prefixos são como "1", "11", "1101", "1101002"
            # Vamos converter em lista de segmentos: "1101002" → [1, 101002] seguindo a hierarquia
            # Hierarquia: 1 dígito → 2 dígitos → 4 dígitos → 7+ dígitos
            num = prefix.replace('.', '')
            segments = []
            if len(num) >= 1:
                segments.append(int(num[:1]))
            if len(num) >= 2:
                segments.append(int(num[:2]))
            if len(num) >= 4:
                segments.append(int(num[:4]))
            if len(num) >= 7:
                segments.append(int(num))
            return segments
        
        sorted_rows = sorted(result, key=sort_key)
        return _cache_set("ipca:categories", [{"code": row[0], "name": row[1]} for row in sorted_rows])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao consultar IPCA: {str(e)}")

# ============================================================================
# RECURRING EXPENSES
# ============================================================================

def _is_fatura_closed(pm: PaymentMethod, today: date) -> bool:
    """Retorna True se a fatura do cartão deve estar fechada hoje."""
    if not (pm.is_card and pm.due_day):
        return False
    due_day = pm.due_day
    if today.month == 12:
        next_due = today.replace(year=today.year + 1, month=1, day=due_day)
    else:
        max_next = calendar.monthrange(today.year, today.month + 1)[1]
        next_due = today.replace(month=today.month + 1, day=min(due_day, max_next))
    closing = next_due - timedelta(days=7)
    return today > closing

def _pm_dict(pm: "PaymentMethod | None") -> dict:
    if not pm:
        return {"id": None, "description": None, "color": None, "is_card": False, "icon_path": None}
    closing_date = None
    if pm.is_card and pm.due_day:
        today = date.today()
        if today.month == 12:
            nd = today.replace(year=today.year + 1, month=1, day=pm.due_day)
        else:
            max_next = calendar.monthrange(today.year, today.month + 1)[1]
            nd = today.replace(month=today.month + 1, day=min(pm.due_day, max_next))
        closing_date = (nd - timedelta(days=7)).isoformat()
    return {
        "id": pm.id,
        "description": pm.description,
        "color": pm.color,
        "is_card": pm.is_card,
        "icon_path": pm.icon_path,
        "due_day": pm.due_day,
        "closing_date": closing_date,
        "is_closed": bool(pm.is_closed) if pm.is_closed is not None else False,
        "is_active": bool(pm.is_active) if pm.is_active is not None else True,
        "user_id": pm.user_id,
        "display_order": pm.display_order,
    }


def _shift_card_date(expense_date: date, pm: "PaymentMethod", today: "date | None" = None) -> date:
    """
    Shift expense_date to next billing month when applicable.
    Normal rule: if expense_date > closing (next_due - 7 days), always shift.
    is_closed rule: if pm.is_closed and expense_date == today, also shift.
                    is_closed only affects expenses being saved *today* —
                    it never retroactively shifts dates in the past/future.
    """
    if not (pm and pm.is_card and pm.due_day):
        return expense_date
    due_day = pm.due_day
    if expense_date.month == 12:
        next_due = expense_date.replace(year=expense_date.year + 1, month=1, day=due_day)
    else:
        max_next = calendar.monthrange(expense_date.year, expense_date.month + 1)[1]
        next_due = expense_date.replace(month=expense_date.month + 1, day=min(due_day, max_next))
    closing = next_due - timedelta(days=7)
    should_shift = expense_date > closing
    if not should_shift and pm.is_closed and today is not None and expense_date == today:
        should_shift = True
    if should_shift:
        max_day = calendar.monthrange(next_due.year, next_due.month)[1]
        return expense_date.replace(year=next_due.year, month=next_due.month, day=min(expense_date.day, max_day))
    return expense_date

def _recurring_dict(r: RecurringExpense) -> dict:
    pm = r.payment_method_rel
    return {
        "id": r.id,
        "description": r.description,
        "total_amount": float(r.total_amount),
        "category_id": r.category_id,
        "category_name": r.category.name if r.category else None,
        "category_emoji": r.category.icon if r.category else None,
        "split_profile_id": r.split_profile_id,
        "split_profile_name": r.split_profile.name if r.split_profile else None,
        "paid_by_user_id": r.paid_by_user_id,
        "paid_by_name": r.paid_by.name if r.paid_by else None,
        "payment_method_id": r.payment_method_id,
        "payment_method": _pm_dict(pm),
        "notes": r.notes,
        "insert_day": r.insert_day or 1,
        "interval": float(r.interval) if r.interval is not None else 0.0,
        "is_active": r.is_active,
        "is_enabled": r.is_enabled if r.is_enabled is not None else True,
        "last_generated_month": r.last_generated_month,
        "created_by_user_id": r.created_by_user_id,
    }

@app.get(f"{settings.API_V1_PREFIX}/recurring")
def list_recurring(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """List all active recurring expenses visible to the current user."""
    items = db.query(RecurringExpense).filter(RecurringExpense.is_active == True).order_by(RecurringExpense.id).limit(500).all()
    return [_recurring_dict(r) for r in items]

@app.post(f"{settings.API_V1_PREFIX}/recurring")
def create_recurring(data: RecurringExpenseCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Create a new recurring expense template."""
    r = RecurringExpense(
        description=data.description,
        total_amount=Decimal(str(data.total_amount)),
        category_id=data.category_id,
        split_profile_id=data.split_profile_id,
        paid_by_user_id=data.paid_by_user_id,
        payment_method_id=data.payment_method_id,
        notes=data.notes,
        insert_day=max(1, min(31, data.insert_day or 1)),
        interval=Decimal(str(data.interval or 0)),
        created_by_user_id=current_user.id,
    )
    db.add(r); db.commit(); db.refresh(r)
    return _recurring_dict(r)

@app.put(f"{settings.API_V1_PREFIX}/recurring/{{recurring_id}}")
def update_recurring(recurring_id: int, data: RecurringExpenseCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Update a recurring expense template."""
    r = db.query(RecurringExpense).filter(RecurringExpense.id == recurring_id, RecurringExpense.is_active == True).first()
    if not r:
        raise HTTPException(status_code=404, detail="Recurring expense not found")
    r.description = data.description
    r.total_amount = Decimal(str(data.total_amount))
    r.category_id = data.category_id
    r.split_profile_id = data.split_profile_id
    r.paid_by_user_id = data.paid_by_user_id
    r.payment_method_id = data.payment_method_id
    r.notes = data.notes
    r.insert_day = max(1, min(31, data.insert_day or 1))
    r.interval = Decimal(str(data.interval or 0))
    db.commit()
    return _recurring_dict(r)

@app.delete(f"{settings.API_V1_PREFIX}/recurring/{{recurring_id}}")
def delete_recurring(recurring_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Soft-delete a recurring expense template."""
    r = db.query(RecurringExpense).filter(RecurringExpense.id == recurring_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Recurring expense not found")
    r.is_active = False
    db.commit()
    return {"message": "Deleted"}

@app.post(f"{settings.API_V1_PREFIX}/recurring/{{recurring_id}}/toggle-enabled")
def toggle_recurring_enabled(recurring_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Ativa ou pausa uma despesa recorrente sem excluí-la."""
    r = db.query(RecurringExpense).filter(RecurringExpense.id == recurring_id, RecurringExpense.is_active == True).first()
    if not r:
        raise HTTPException(status_code=404, detail="Recurring expense not found")
    current = r.is_enabled if r.is_enabled is not None else True
    r.is_enabled = not current
    db.commit()
    return _recurring_dict(r)

@app.post(f"{settings.API_V1_PREFIX}/recurring/generate")
def generate_recurring(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    Generate expenses for the current month from all active recurring templates.
    Skips templates that have already been generated this month.
    Returns the list of created expense ids.
    """
    today = datetime.utcnow().date()
    current_month_str = today.strftime("%Y-%m")

    items = db.query(RecurringExpense).filter(
        RecurringExpense.is_active == True,
        RecurringExpense.is_enabled != False,
    ).all()
    created_ids = []
    skipped = 0

    for r in items:
        if r.last_generated_month == current_month_str:
            skipped += 1
            continue
        insert_day = max(1, min(31, r.insert_day or 1))
        last_day = calendar.monthrange(today.year, today.month)[1]
        expense_date = today.replace(day=min(insert_day, last_day))
        # Reuse ExpenseService to get correct split calculation
        expense = ExpenseService.create_expense(
            db=db,
            description=r.description,
            total_amount=Decimal(str(r.total_amount)),
            category_id=r.category_id,
            split_profile_id=r.split_profile_id,
            paid_by_user_id=r.paid_by_user_id,
            expense_date=expense_date,
            installments=1,
            notes=r.notes,
            payment_method_id=r.payment_method_id,
            created_by_user_id=current_user.id,
        )
        r.last_generated_month = current_month_str
        created_ids.append(expense.id)

    db.commit()
    return {"generated": len(created_ids), "skipped": skipped, "expense_ids": created_ids}

@app.get(f"{settings.API_V1_PREFIX}/inflation/locations")
def list_inflation_locations(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """List available D1C/D1N locations from ipca table"""
    cached = _cache_get("ipca:locations", 21600)
    if cached is not None:
        return cached
    from sqlalchemy import text
    result = db.execute(text('SELECT DISTINCT "D1C", "D1N" FROM ipca WHERE "D1C" IS NOT NULL ORDER BY "D1C"')).fetchall()
    return _cache_set("ipca:locations", [{"code": row[0], "name": row[1]} for row in result])

@app.get(f"{settings.API_V1_PREFIX}/inflation/months")
def list_inflation_months(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """List available year-months from ipca table, most recent first"""
    cached = _cache_get("ipca:months", 21600)
    if cached is not None:
        return cached
    from sqlalchemy import text
    result = db.execute(text(
        'SELECT DISTINCT "D3C" FROM ipca WHERE "D3C" IS NOT NULL ORDER BY "D3C" DESC'
    )).fetchall()
    months = []
    for row in result:
        d3c = str(row[0])
        if len(d3c) == 6:
            months.append(f"{d3c[:4]}-{d3c[4:]}")
    return _cache_set("ipca:months", {"months": months, "latest": months[0] if months else None})

_BASKET_WINDOW = 12  # meses da janela móvel que define os pesos da cesta em "Minha inflação"


@app.get(f"{settings.API_V1_PREFIX}/inflation/data")
def get_inflation_data(
    d1c: int = Query(1, description="D1C location code (1=Brasil, 4801=RJ)"),
    months: Optional[str] = Query(None, description="Comma-separated YYYY-MM months to include"),
    category_ids: Optional[str] = Query(None, description="Comma-separated category IDs"),
    user_ids: Optional[str] = Query(None, description="Comma-separated user IDs"),
    expense_type: Optional[str] = Query(None, description="Filter: 'individual', 'shared', or None for all"),
    no_adjust: bool = Query(False, description="If true, use raw amounts (no inflation adjustment) in price_volume"),
    pm_ids: Optional[str] = Query(None, description="Comma-separated payment method IDs"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from sqlalchemy import text
    from collections import defaultdict

    filter_months = set(months.split(',')) if months else None
    filter_cat_ids = set(int(x) for x in category_ids.split(',')) if category_ids else None
    filter_user_ids = set(int(x) for x in user_ids.split(',')) if user_ids else None
    filter_pm_ids = set(int(x) for x in pm_ids.split(',')) if pm_ids else None

    # 1. Buscar parcelas visíveis com categoria e código IPCA
    # Quando filter_months é informado, filtra no SQL para evitar carregar toda a tabela — mas com meses a
    # mais que entram só nos pesos da cesta (ver passo 4): 11 antes do primeiro mês selecionado e, se o
    # histórico ainda for curto, até completar os 12 primeiros meses de dados.
    sql_date_filter = ""
    sql_pm_filter = ""
    sql_params: dict = {"uid": current_user.id}
    visible_sql = """
        WHERE e.id IN (
            SELECT DISTINCT e2.id FROM expenses e2
            LEFT JOIN split_profile_users spu ON spu.profile_id = e2.split_profile_id
            WHERE e2.paid_by_user_id = :uid OR spu.user_id = :uid
        )"""
    if filter_pm_ids:
        sql_pm_filter = "AND e.payment_method_id = ANY(:pm_ids)"
        sql_params["pm_ids"] = list(filter_pm_ids)
    if filter_months:
        parsed = sorted(filter_months)
        min_y, min_m = map(int, min(parsed).split('-'))
        max_y, max_m = map(int, max(parsed).split('-'))
        start_idx = min_y * 12 + (min_m - 1) - (_BASKET_WINDOW - 1)
        end_idx = max_y * 12 + max_m  # primeiro mês depois do último selecionado
        first_due = db.execute(text(f"""
            SELECT MIN(es.due_date) FROM expense_splits es JOIN expenses e ON es.expense_id = e.id
            {visible_sql} {sql_pm_filter}
        """), sql_params).scalar()
        if first_due:
            end_idx = max(end_idx, first_due.year * 12 + first_due.month - 1 + _BASKET_WINDOW)
        sql_params["sql_start"] = date(start_idx // 12, start_idx % 12 + 1, 1)
        sql_params["sql_end"] = date(end_idx // 12, end_idx % 12 + 1, 1)
        sql_date_filter = "AND es.due_date >= :sql_start AND es.due_date < :sql_end"

    splits_raw = db.execute(text(f"""
        SELECT es.user_id, es.user_amount, es.due_date, e.category_id,
               c.ipca_category_code, c.name as cat_name, c.icon as cat_icon,
               COALESCE(es.user_percentage, 1.0) as user_pct,
               e.id as expense_id, u.name as user_name
        FROM expense_splits es
        JOIN expenses e ON es.expense_id = e.id
        JOIN categories c ON e.category_id = c.id
        JOIN users u ON es.user_id = u.id
        {visible_sql}
        {sql_date_filter}
        {sql_pm_filter}
        ORDER BY es.due_date
    """), sql_params).fetchall()

    filtered = []
    basket_rows = []  # mesmos filtros, exceto o de meses: alimentam os pesos da cesta
    # Track ALL splits per expense per month to detect shared expenses (needs full scan before filtering)
    expense_month_users = defaultdict(lambda: defaultdict(set))  # {expense_id: {month_str: set(user_ids)}}

    for r in splits_raw:
        user_id, user_amount, due_date, category_id, ipca_code, cat_name, cat_icon, user_pct, expense_id, user_name = r
        month_str = f"{due_date.year}-{str(due_date.month).zfill(2)}"
        expense_month_users[expense_id][month_str].add(user_id)
        if filter_cat_ids and category_id not in filter_cat_ids:
            continue
        if filter_user_ids and user_id not in filter_user_ids:
            continue
        if user_id == current_user.id and ipca_code:
            basket_rows.append((float(user_amount), due_date, ipca_code, expense_id, month_str))
        if filter_months and month_str not in filter_months:
            continue
        filtered.append((user_id, float(user_amount), due_date, category_id, ipca_code, cat_name, cat_icon or 'hgi:Folder01', month_str, float(user_pct), expense_id, user_name))

    if not filtered:
        return {"my_inflation": [], "ipca_geral": [], "adjusted_by_month": [],
                "category_inflation": [], "price_volume": [], "shared_by_user_adj": []}

    # 2. IPCA para localização selecionada
    ipca_raw = db.execute(text("""
        SELECT "D4C", "D3C", "V"
        FROM ipca WHERE "D1C" = :d1c AND "D2C" = 63 AND "V" IS NOT NULL
    """), {"d1c": d1c}).fetchall()

    ipca_dict = {(row[0], row[1]): float(row[2]) for row in ipca_raw}
    ipca_geral_dict = {d3c: v for (d4c, d3c), v in ipca_dict.items() if d4c == 7169}

    months_in_splits = sorted(set(r[2].year * 100 + r[2].month for r in filtered))
    if not months_in_splits:
        return {"my_inflation": [], "ipca_geral": [], "adjusted_by_month": [],
                "category_inflation": [], "price_volume": [], "shared_by_user_adj": []}
    max_month = months_in_splits[-1]

    # Pré-calcular v_accum para cada (ipca_code, month_int) único
    # v_accum[code][month] = IPCA acumulado (composto) dos meses POSTERIORES a month (exclui o próprio), em %
    # Percorre months_in_splits de trás pra frente, O(codes × months)
    unique_codes = {r[4] for r in filtered if r[4]}
    v_accum_cache: dict = {}
    for code in unique_codes:
        factor = 1.0
        v_accum_cache[code] = {}
        # Iterar de trás pra frente: para cada mês, o fator posterior é o produto que já temos
        for m in reversed(months_in_splits):
            v_accum_cache[code][m] = (factor - 1) * 100
            factor *= 1 + ipca_dict.get((code, m), 0.0) / 100

    # 3. Cálculo principal por mês
    monthly_den = defaultdict(float)
    monthly_adj = defaultdict(float)
    monthly_adj_individual = defaultdict(float)
    monthly_adj_shared = defaultdict(float)
    # Per-category
    cat_monthly_num = defaultdict(lambda: defaultdict(float))
    cat_monthly_den = defaultdict(lambda: defaultdict(float))
    cat_monthly_adj = defaultdict(lambda: defaultdict(float))   # adj valor per cat/month
    cat_monthly_raw = defaultdict(lambda: defaultdict(float))   # raw (non-adj) valor per cat/month
    cat_monthly_count = defaultdict(lambda: defaultdict(float))   # weighted volume per cat/month
    cat_info = {}
    # Shared-by-user: only include splits from shared expenses (>1 user in same month)
    shared_user_monthly_adj = defaultdict(lambda: defaultdict(float))  # {user_name: {month: adj_amount}}

    for user_id, user_amount, due_date, category_id, ipca_code, cat_name, cat_icon, month_str, user_pct, expense_id, user_name in filtered:
        month_int = due_date.year * 100 + due_date.month
        v = ipca_dict.get((ipca_code, month_int), 0.0) if ipca_code else 0.0
        v_accum = v_accum_cache.get(ipca_code, {}).get(month_int, 0.0) if ipca_code else 0.0
        user_amount_adj = round(user_amount * (1 + v_accum / 100), 2)

        users_in_month = expense_month_users[expense_id].get(month_str, set())
        is_shared = len(users_in_month) > 1

        # Only include logged-in user's splits in the main aggregates
        if user_id == current_user.id:
            # Apply expense_type filter
            if expense_type == 'individual' and is_shared:
                pass  # skip shared expenses for individual-only view
            elif expense_type == 'shared' and not is_shared:
                pass  # skip individual expenses for shared-only view
            else:
                # Only include in IPCA weighting if the category has an IPCA code
                if ipca_code:
                    monthly_den[month_str] += user_amount
                    cat_monthly_num[category_id][month_str] += user_amount * v
                    cat_monthly_den[category_id][month_str] += user_amount
                monthly_adj[month_str] += user_amount_adj
                if is_shared:
                    monthly_adj_shared[month_str] += user_amount_adj
                else:
                    monthly_adj_individual[month_str] += user_amount_adj
                cat_monthly_adj[category_id][month_str] += user_amount_adj
                cat_monthly_raw[category_id][month_str] += user_amount
                cat_monthly_count[category_id][month_str] += user_pct
        cat_info[category_id] = (cat_name, cat_icon)

        # Shared-by-user breakdown
        if is_shared:
            shared_user_monthly_adj[user_name][month_str] += user_amount_adj

    sorted_months = sorted(monthly_adj.keys())

    # 4. Minha Inflação: cesta com os SEUS pesos, como o IPCA faz com a POF, mas móvel (MAT).
    # Peso de cada código IPCA no mês m = seu gasto nele nos 12 meses até m (inclusive), independente dos
    # meses selecionados no filtro. Um gasto pontual pesa no máximo 1/12 da cesta, e uma categoria comprada
    # num mês continua na cesta nos seguintes — as quedas de preço dela também entram, não só os picos.
    # Enquanto o histórico não tem 12 meses (janela incompleta), a cesta é a dos 12 primeiros meses de dados,
    # como o IBGE usa os pesos de uma pesquisa de orçamento: evita que os primeiros meses dependam de 1–2 meses.
    # Taxa do mês = Σ peso × IPCA do código no mês ÷ Σ peso (só códigos com IPCA publicado no mês).
    # Acumulado composto: Π(1 + taxa) − 1, como o IBGE divulga.
    spend_by_code_month = defaultdict(lambda: defaultdict(float))  # {code: {month_idx: R$}}
    for amount, due_date, code, expense_id, month_str in basket_rows:
        is_shared = len(expense_month_users[expense_id].get(month_str, set())) > 1
        if (expense_type == 'individual' and is_shared) or (expense_type == 'shared' and not is_shared):
            continue
        spend_by_code_month[code][due_date.year * 12 + due_date.month - 1] += amount
    first_idx = min((i for by_month in spend_by_code_month.values() for i in by_month), default=None)

    def _basket_rate(m: str):
        y, mo = map(int, m.split('-'))
        idx, month_int = y * 12 + mo - 1, y * 100 + mo
        win_end = idx if first_idx is None else max(idx, first_idx + _BASKET_WINDOW - 1)
        num = den = 0.0
        for code, by_month in spend_by_code_month.items():
            v = ipca_dict.get((code, month_int))
            if v is None:
                continue
            w = sum(by_month.get(i, 0.0) for i in range(win_end - _BASKET_WINDOW + 1, win_end + 1))
            num += w * v
            den += w
        return num / den if den > 0 else 0.0

    def _compound(acc: float, rate: float) -> float:
        return ((1 + acc / 100) * (1 + rate / 100) - 1) * 100

    my_inflation, cumulative = [], 0.0
    for m in sorted_months:
        rate = _basket_rate(m)
        cumulative = _compound(cumulative, rate)
        my_inflation.append({"month": m, "rate": round(rate, 2), "cumulative": round(cumulative, 2)})

    # 5. IPCA Geral acumulado (composto)
    ipca_geral, geral_cum = [], 0.0
    for m in sorted_months:
        rate = ipca_geral_dict.get(int(m.replace("-", "")), 0.0)
        geral_cum = _compound(geral_cum, rate)
        ipca_geral.append({"month": m, "rate": rate, "cumulative": round(geral_cum, 2)})

    # 6. Ajustado por mês
    adjusted_by_month = [
        {
            "month": m,
            "adjusted": round(monthly_adj[m], 2),
            "nominal": round(monthly_den[m], 2),
            "individual": round(monthly_adj_individual[m], 2),
            "shared": round(monthly_adj_shared[m], 2)
        }
        for m in sorted_months
    ]

    # 7. Inflação por categoria (acumulada e mensal para tooltip)
    category_inflation = []
    for cat_id, month_num_dict in cat_monthly_num.items():
        name, icon = cat_info.get(cat_id, ('?', '📁'))
        cum, series = 0.0, []
        for m in sorted_months:
            den = cat_monthly_den[cat_id].get(m, 0.0)
            rate = month_num_dict.get(m, 0.0) / den if den > 0 else 0.0
            cum = _compound(cum, rate)
            series.append({"month": m, "rate": round(rate, 2), "cumulative": round(cum, 2)})
        if any(d["rate"] != 0 for d in series):
            category_inflation.append({"category_id": cat_id, "name": name, "icon": icon, "series": series})
    category_inflation.sort(key=lambda x: abs(sum(d["cumulative"] for d in x["series"])), reverse=True)

    # 8. Análise Média x Último Mês (efeito preço + volume)
    # Lógica Excel:
    #   prev_months = todos os meses EXCETO o último
    #   volume_prev[cat] = count de transações nos meses anteriores (COUNT)
    #   valor_prev[cat] = SUM(user_amount) nos meses anteriores
    #   P (avg_vol_prev) = SUM(volume por mês anterior) / count(meses anteriores)
    #   Q (avg_valor_prev) = valor_prev / P
    #   S (avg_price_prev) = Q / P = avg_valor_prev / avg_vol_prev
    #   volume_last[cat] = count de transações no último mês
    #   valor_last[cat] = SUM(user_amount) no último mês
    #   T (avg_price_last) = valor_last / volume_last
    #   Efeito preço = (T - S) * N  onde N = volume_last
    #   Efeito volume = (N - P) * S
    if len(sorted_months) < 2:
        price_volume = []
    else:
        last_month = sorted_months[-1]
        prev_months = sorted_months[:-1]
        n_prev = len(prev_months)

        cat_monthly_val = cat_monthly_raw if no_adjust else cat_monthly_adj
        price_volume = []
        for cat_id in cat_monthly_count:
            name, icon = cat_info.get(cat_id, ('?', '📁'))
            # P: avg monthly count in prev months
            p = sum(cat_monthly_count[cat_id].get(m, 0) for m in prev_months) / n_prev if n_prev > 0 else 0.0
            # Q: avg valor in prev months
            q = sum(cat_monthly_val[cat_id].get(m, 0.0) for m in prev_months) / n_prev if n_prev > 0 else 0.0
            # S: avg price (ticket médio) in prev months
            s = q / p if p > 0 else 0.0
            # N: count last month
            n_last = cat_monthly_count[cat_id].get(last_month, 0)
            # T: avg price last month
            valor_last_adj = cat_monthly_val[cat_id].get(last_month, 0.0)
            t = valor_last_adj / n_last if n_last > 0 else 0.0
            # Effects (in R$)
            preco = round((t - s) * n_last, 2)
            volume = round((n_last - p) * s, 2)
            # Effects as %
            base = q  # avg monthly adj spend in prev
            preco_pct = round(preco / base * 100, 1) if base > 0 else 0.0
            volume_pct = round(volume / base * 100, 1) if base > 0 else 0.0
            if p > 0 or n_last > 0:
                price_volume.append({
                    "category_id": cat_id, "name": name, "icon": icon,
                    "avg_price_prev": round(s, 2), "avg_price_last": round(t, 2),
                    "vol_prev": round(p, 1), "vol_last": n_last,
                    "efeito_preco": preco, "efeito_volume": volume,
                    "efeito_preco_pct": preco_pct, "efeito_volume_pct": volume_pct,
                    "avg_spend_prev": round(q, 2),
                    "avg_spend_last": round(valor_last_adj, 2)
                })
        price_volume.sort(key=lambda x: abs(x["efeito_preco"]) + abs(x["efeito_volume"]), reverse=True)

    # 9. Shared-by-user adjusted totals per month
    all_shared_user_names = sorted(shared_user_monthly_adj.keys())
    shared_by_user_adj = []
    for m in sorted_months:
        row = {"month": m}
        has_data = False
        for uname in all_shared_user_names:
            val = round(shared_user_monthly_adj[uname].get(m, 0.0), 2)
            row[uname] = val
            if val > 0:
                has_data = True
        if has_data:
            shared_by_user_adj.append(row)

    return {
        "my_inflation": my_inflation,
        "ipca_geral": ipca_geral,
        "adjusted_by_month": adjusted_by_month,
        "category_inflation": category_inflation,
        "price_volume": price_volume,
        "shared_by_user_adj": shared_by_user_adj,
        "max_month": sorted_months[-1] if sorted_months else None,
        "months": sorted_months
    }

@app.post(f"{settings.API_V1_PREFIX}/categories")
def create_category(
    data: CategoryCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin)
):
    """Create new category (admin only) - REATIVA SE JÁ EXISTIR INATIVA"""
    existing = db.query(Category).filter(Category.name == data.name).first()
    
    if existing:
        if existing.is_active:
            raise HTTPException(status_code=400, detail="Category already exists")
        else:
            existing.is_active = True
            existing.description = data.description
            existing.icon = data.icon
            existing.color = data.color
            existing.ipca_category_code = data.ipca_category_code
            existing.ipca_category_name = data.ipca_category_name
            db.commit()
            db.refresh(existing)
            return {"id": existing.id, "name": existing.name, "message": "Category reactivated"}
    
    category = Category(
        name=data.name,
        description=data.description,
        icon=data.icon,
        color=data.color,
        ipca_category_code=data.ipca_category_code,
        ipca_category_name=data.ipca_category_name
    )
    db.add(category)
    db.commit()
    db.refresh(category)
    return {"id": category.id, "name": category.name}

@app.put(f"{settings.API_V1_PREFIX}/categories/reorder")
def reorder_categories(
    data: CategoryReorder,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin)
):
    """Reorder categories by updating display_order (admin only)"""
    try:
        cats = {c.id: c for c in db.query(Category).filter(Category.id.in_(data.category_ids)).all()}
        for index, category_id in enumerate(data.category_ids):
            if category_id in cats:
                cats[category_id].display_order = index

        db.commit()
        return {"message": "Categories reordered successfully"}
    except Exception as e:
        db.rollback()
        if "display_order" in str(e):
            raise HTTPException(
                status_code=400, 
                detail="Database needs migration. Run: ALTER TABLE categories ADD COLUMN display_order INTEGER DEFAULT 0;"
            )
        raise HTTPException(status_code=500, detail=f"Error reordering: {str(e)}")

@app.put(f"{settings.API_V1_PREFIX}/categories/{{category_id}}")
def update_category(
    category_id: int,
    data: CategoryCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin)
):
    """Update category (admin only)"""
    category = db.query(Category).filter(Category.id == category_id).first()
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    
    if data.name != category.name:
        existing = db.query(Category).filter(Category.name == data.name, Category.id != category_id).first()
        if existing and existing.is_active:
            raise HTTPException(status_code=400, detail="Category name already in use")
    
    category.name = data.name
    category.description = data.description
    category.icon = data.icon
    category.color = data.color
    category.ipca_category_code = data.ipca_category_code
    category.ipca_category_name = data.ipca_category_name
    
    db.commit()
    return {"message": "Category updated"}

@app.delete(f"{settings.API_V1_PREFIX}/categories/{{category_id}}")
def delete_category(category_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Delete category (admin only) - Soft delete se tiver expenses"""
    category = db.query(Category).filter(Category.id == category_id).first()
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    
    has_expenses = db.query(Expense).filter(Expense.category_id == category_id).first()
    
    if has_expenses:
        category.is_active = False
        db.commit()
        return {"message": "Category deactivated", "soft_delete": True}
    else:
        db.delete(category)
        db.commit()
        return {"message": "Category deleted", "soft_delete": False}

# ============================================================================
# PAYMENT METHOD ENDPOINTS
# ============================================================================

@app.get(f"{settings.API_V1_PREFIX}/payment-methods")
def list_payment_methods(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """List payment methods for the current user, ordered by display_order."""
    methods = db.query(PaymentMethod).filter(
        PaymentMethod.user_id == current_user.id,
        PaymentMethod.is_active == True,
    ).order_by(PaymentMethod.display_order).all()
    today = date.today()
    dirty = False
    for pm in methods:
        if not (pm.is_card and pm.due_day):
            continue
        should_be_closed = _is_fatura_closed(pm, today)
        if bool(pm.is_closed or False) != should_be_closed:
            pm.is_closed = should_be_closed
            dirty = True
    if dirty:
        db.commit()
    return [_pm_dict(pm) for pm in methods]

@app.post(f"{settings.API_V1_PREFIX}/payment-methods")
def create_payment_method(
    data: PaymentMethodCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Create a payment method for the current user."""
    max_order = db.query(func.max(PaymentMethod.display_order)).filter(
        PaymentMethod.user_id == current_user.id
    ).scalar() or 0
    pm = PaymentMethod(
        description=data.description,
        color=data.color,
        is_card=data.is_card,
        icon_path=data.icon_path,
        user_id=current_user.id,
        due_day=data.due_day if data.is_card else None,
        display_order=max_order + 1,
    )
    db.add(pm)
    db.commit()
    db.refresh(pm)
    return _pm_dict(pm)

@app.put(f"{settings.API_V1_PREFIX}/payment-methods/reorder")
def reorder_payment_methods(
    data: PaymentMethodReorder,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Reorder payment methods by updating display_order."""
    methods = {pm.id: pm for pm in db.query(PaymentMethod).filter(
        PaymentMethod.id.in_(data.payment_method_ids),
        PaymentMethod.user_id == current_user.id
    ).all()}
    for index, pm_id in enumerate(data.payment_method_ids):
        if pm_id in methods:
            methods[pm_id].display_order = index
    db.commit()
    return {"message": "Reordered"}

@app.put(f"{settings.API_V1_PREFIX}/payment-methods/{{pm_id}}")
def update_payment_method(
    pm_id: int,
    data: PaymentMethodCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Update a payment method (owner only)."""
    pm = db.query(PaymentMethod).filter(
        PaymentMethod.id == pm_id, PaymentMethod.user_id == current_user.id
    ).first()
    if not pm:
        raise HTTPException(status_code=404, detail="Payment method not found")
    pm.description = data.description
    pm.color = data.color
    pm.is_card = data.is_card
    pm.icon_path = data.icon_path
    pm.due_day = data.due_day if data.is_card else None
    db.commit()
    db.refresh(pm)
    return _pm_dict(pm)

@app.post(f"{settings.API_V1_PREFIX}/payment-methods/{{pm_id}}/toggle-closed")
def toggle_payment_method_closed(
    pm_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Toggle is_closed flag for a card payment method (owner only)."""
    pm = db.query(PaymentMethod).filter(
        PaymentMethod.id == pm_id, PaymentMethod.user_id == current_user.id
    ).first()
    if not pm:
        raise HTTPException(status_code=404, detail="Payment method not found")
    if not pm.is_card:
        raise HTTPException(status_code=400, detail="Apenas cartões podem ser fechados")
    pm.is_closed = not pm.is_closed
    db.commit()
    db.refresh(pm)
    return _pm_dict(pm)

@app.delete(f"{settings.API_V1_PREFIX}/payment-methods/{{pm_id}}")
def delete_payment_method(
    pm_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Delete a payment method (owner only).
    Se houver despesas associadas faz soft-delete (is_active=False),
    preservando o histórico. Se não houver, remove da base definitivamente.
    """
    pm = db.query(PaymentMethod).filter(
        PaymentMethod.id == pm_id, PaymentMethod.user_id == current_user.id
    ).first()
    if not pm:
        raise HTTPException(status_code=404, detail="Payment method not found")
    in_use = db.query(Expense.id).filter(Expense.payment_method_id == pm_id).first()
    if in_use:
        pm.is_active = False
        db.commit()
        return {"message": "Payment method archived"}
    db.delete(pm)
    db.commit()
    return {"message": "Payment method deleted"}

@app.get(f"{settings.API_V1_PREFIX}/payment-methods/icons-library")
def list_icons_library(current_user: User = Depends(get_current_user)):
    """List all icons: bundled library + user uploads."""
    lib = sorted(glob.glob("/app/icons/library/*"))
    uploads = sorted(glob.glob("/app/icons/uploads/*"))
    icons = [f"/icons/library/{os.path.basename(f)}" for f in lib] + \
            [f"/icons/uploads/{os.path.basename(f)}" for f in uploads]
    return {"icons": icons}

@app.delete(f"{settings.API_V1_PREFIX}/payment-methods/icons-library/{{filename}}")
def delete_library_icon(filename: str, current_user: User = Depends(get_current_user)):
    """Delete an icon from the gallery. Admin only."""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only")
    safe_name = os.path.basename(filename)
    # Try uploads first, then bundled library
    for directory in ("/app/icons/uploads", "/app/icons/library"):
        try:
            os.remove(os.path.join(directory, safe_name))
            return {"message": "Deleted"}
        except FileNotFoundError:
            continue
    raise HTTPException(status_code=404, detail="Icon not found")

@app.post(f"{settings.API_V1_PREFIX}/payment-methods/upload-icon")
async def upload_payment_method_icon(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user)
):
    """Upload a PNG icon for a payment method. Returns the icon_path."""
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="Apenas imagens são permitidas")
    ext = os.path.splitext(file.filename or "icon.png")[1] or ".png"
    filename = f"{uuid.uuid4().hex}{ext}"
    dest = f"/app/icons/uploads/{filename}"
    contents = await file.read()
    with open(dest, "wb") as f:
        f.write(contents)
    return {"icon_path": f"/icons/uploads/{filename}"}


# ============================================================================
# SPLIT PROFILE ENDPOINTS - COM UPDATE
# ============================================================================

@app.get(f"{settings.API_V1_PREFIX}/profiles")
def list_profiles(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """List split profiles - admin vê todos, usuário comum vê apenas os que faz parte"""
    query = db.query(SplitProfile).options(
        joinedload(SplitProfile.users)
    ).filter(SplitProfile.is_active == True)

    if not current_user.is_admin:
        user_profile_ids = db.query(SplitProfileUser.profile_id).filter(
            SplitProfileUser.user_id == current_user.id
        ).subquery()
        query = query.filter(SplitProfile.id.in_(user_profile_ids))

    profiles = query.order_by(SplitProfile.display_order).all()
    
    return [{
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "emoji": p.emoji or '⚖️',
        "display_order": p.display_order or 0,
        "users": [{"user_id": u.user_id, "percentage": float(u.percentage)} for u in p.users]
    } for p in profiles]

@app.post(f"{settings.API_V1_PREFIX}/profiles")
def create_profile(
    data: ProfileCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin)
):
    """Create split profile (admin only)"""
    total = sum(u.percentage for u in data.users)
    if not (0.9999 <= total <= 1.0001):
        raise HTTPException(status_code=400, detail=f"Percentages must sum to 100% (got {total*100}%)")
    
    profile = SplitProfile(name=data.name, description=data.description, emoji=data.emoji or '⚖️')
    db.add(profile)
    db.flush()
    
    for u in data.users:
        profile_user = SplitProfileUser(
            profile_id=profile.id,
            user_id=u.user_id,
            percentage=Decimal(str(u.percentage))
        )
        db.add(profile_user)
    
    db.commit()
    return {"id": profile.id, "name": profile.name}

@app.put(f"{settings.API_V1_PREFIX}/profiles/{{profile_id}}")
def update_profile(
    profile_id: int,
    data: ProfileCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin)
):
    """Update profile (admin only). Se from_month informado, recalcula expense_splits a partir desse mês."""
    profile = db.query(SplitProfile).filter(SplitProfile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    
    total = sum(u.percentage for u in data.users)
    if not (0.9999 <= total <= 1.0001):
        raise HTTPException(status_code=400, detail="Percentages must sum to 100%")
    
    try:
        profile.name = data.name
        profile.description = data.description
        profile.emoji = data.emoji or '⚖️'
        
        # Atualizar usuários do perfil
        db.query(SplitProfileUser).filter(SplitProfileUser.profile_id == profile_id).delete()
        for u in data.users:
            db.add(SplitProfileUser(
                profile_id=profile.id,
                user_id=u.user_id,
                percentage=Decimal(str(u.percentage))
            ))
        
        # Se from_month informado, recalcular expense_splits a partir desse mês
        splits_updated = 0
        if data.from_month:
            try:
                from_date = datetime.strptime(data.from_month + "-01", "%Y-%m-%d").date()
            except ValueError:
                raise HTTPException(status_code=400, detail="from_month deve estar no formato YYYY-MM")
            
            expenses = db.query(Expense).filter(Expense.split_profile_id == profile_id).all()
            new_users = [{"user_id": u.user_id, "percentage": float(u.percentage)} for u in data.users]

            # Batch: todos os splits afetados em 1 query, agrupados por expense
            expense_ids_list = [e.id for e in expenses]
            all_splits = db.query(ExpenseSplit).filter(
                ExpenseSplit.expense_id.in_(expense_ids_list),
                ExpenseSplit.due_date >= from_date
            ).all() if expense_ids_list else []
            splits_by_exp: dict = {}
            for s in all_splits:
                splits_by_exp.setdefault(s.expense_id, []).append(s)

            for expense in expenses:
                splits_to_update = splits_by_exp.get(expense.id)
                if not splits_to_update:
                    continue

                # Agrupar por installment_number
                installments_map: dict = {}
                for s in splits_to_update:
                    installments_map.setdefault(s.installment_number, []).append(s)
                
                for inst_num, inst_splits in installments_map.items():
                    installment_amount = float(inst_splits[0].installment_amount)
                    due_date = inst_splits[0].due_date
                    for old_split in inst_splits:
                        db.delete(old_split)
                    db.flush()  # garante que os deletes são processados antes dos inserts
                    for ud in new_users:
                        user_amount = round(installment_amount * ud["percentage"], 2)
                        paid_amount = installment_amount if expense.paid_by_user_id == ud["user_id"] else 0.0
                        db.add(ExpenseSplit(
                            expense_id=expense.id,
                            user_id=ud["user_id"],
                            installment_number=inst_num,
                            installment_amount=Decimal(str(installment_amount)),
                            user_percentage=Decimal(str(ud["percentage"])),
                            user_amount=Decimal(str(user_amount)),
                            paid_amount=Decimal(str(paid_amount)),
                            balance=Decimal(str(paid_amount - user_amount)),
                            due_date=due_date
                        ))
                        splits_updated += 1
        
        db.commit()
        
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        import traceback
        print(f"❌ Erro em update_profile: {traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Erro ao atualizar perfil: {str(e)}")
    
    if data.from_month:
        return {"message": f"Perfil atualizado. {splits_updated} splits recalculados a partir de {data.from_month}"}
    return {"message": "Profile updated"}

@app.delete(f"{settings.API_V1_PREFIX}/profiles/{{profile_id}}")
def delete_profile(profile_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Delete profile (admin only) - Soft delete se tiver expenses"""
    profile = db.query(SplitProfile).filter(SplitProfile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    
    has_expenses = db.query(Expense).filter(Expense.split_profile_id == profile_id).first()
    
    if has_expenses:
        profile.is_active = False
        db.commit()
        return {"message": "Profile deactivated", "soft_delete": True}
    else:
        db.query(SplitProfileUser).filter(SplitProfileUser.profile_id == profile_id).delete()
        db.delete(profile)
        db.commit()
        return {"message": "Profile deleted", "soft_delete": False}

@app.put(f"{settings.API_V1_PREFIX}/profiles/{{profile_id}}/reorder")
def reorder_profile(
    profile_id: int, 
    data: dict, 
    db: Session = Depends(get_db), 
    _: User = Depends(require_admin)
):
    """Reorder profile (admin only)"""
    profile = db.query(SplitProfile).filter(SplitProfile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    
    profile.display_order = data.get("display_order", 0)
    db.commit()
    return {"message": "Profile reordered successfully"}

@app.get(f"{settings.API_V1_PREFIX}/profiles/{{profile_id}}/expense-months")
def list_profile_expense_months(profile_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """List all months that have expenses with this profile"""
    months = db.query(
        func.to_char(ExpenseSplit.due_date, 'YYYY-MM').label('month')
    ).join(Expense, ExpenseSplit.expense_id == Expense.id).filter(
        Expense.split_profile_id == profile_id
    ).distinct().order_by(func.to_char(ExpenseSplit.due_date, 'YYYY-MM')).all()
    return [{"value": m[0], "label": m[0]} for m in months]

@app.put(f"{settings.API_V1_PREFIX}/profiles/{{profile_id}}/update-splits-from-month")
def update_profile_splits_from_month(profile_id: int, data: dict, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Update expense_splits for this profile starting from a specific month"""
    from_month = data.get("from_month")
    new_users = data.get("users", [])
    if not from_month:
        raise HTTPException(status_code=400, detail="from_month is required")
    
    from_date = datetime.strptime(from_month + "-01", "%Y-%m-%d").date()
    expenses = db.query(Expense).filter(Expense.split_profile_id == profile_id).all()

    # Batch: todos os splits afetados em 1 query, agrupados por expense
    expense_ids_list = [e.id for e in expenses]
    all_splits = db.query(ExpenseSplit).filter(
        ExpenseSplit.expense_id.in_(expense_ids_list),
        ExpenseSplit.due_date >= from_date
    ).all() if expense_ids_list else []
    splits_by_exp = {}
    for s in all_splits:
        splits_by_exp.setdefault(s.expense_id, []).append(s)

    updated_count = 0
    for expense in expenses:
        splits_to_update = splits_by_exp.get(expense.id)

        if not splits_to_update:
            continue
        
        installments_map = {}
        for split in splits_to_update:
            if split.installment_number not in installments_map:
                installments_map[split.installment_number] = []
            installments_map[split.installment_number].append(split)
        
        for inst_num, inst_splits in installments_map.items():
            installment_amount = float(inst_splits[0].installment_amount)
            due_date = inst_splits[0].due_date
            
            for old_split in inst_splits:
                db.delete(old_split)
            
            for user_data in new_users:
                user_id = user_data["user_id"]
                percentage = user_data["percentage"]
                user_amount = round(installment_amount * percentage, 2)
                paid_amount = installment_amount if expense.paid_by_user_id == user_id else 0
                balance = paid_amount - user_amount
                
                new_split = ExpenseSplit(
                    expense_id=expense.id, user_id=user_id, installment_number=inst_num,
                    installment_amount=installment_amount, user_percentage=percentage,
                    user_amount=user_amount, paid_amount=paid_amount, balance=balance, due_date=due_date
                )
                db.add(new_split)
                updated_count += 1
    
    db.query(SplitProfileUser).filter(SplitProfileUser.profile_id == profile_id).delete()
    for user_data in new_users:
        db.add(SplitProfileUser(profile_id=profile_id, user_id=user_data["user_id"], percentage=user_data["percentage"]))
    
    db.commit()
    return {"message": f"Profile updated. {updated_count} splits recalculated from {from_month}"}

# ============================================================================
# EXPENSE ENDPOINTS - COM UPDATE E FILTRO POR MÊS
# ============================================================================

def _send_push_bg(profile_id, exclude_user_id, title, body, data, action_type):
    """Envia push em background thread com sua própria sessão de DB."""
    from database import SessionLocal
    db = SessionLocal()
    try:
        FirebaseService.send_to_profile_users(
            db=db,
            profile_id=profile_id,
            exclude_user_id=exclude_user_id,
            title=title,
            body=body,
            data=data,
            action_type=action_type,
        )
    except Exception as e:
        print(f"⚠️ Erro ao enviar push: {e}")
    finally:
        db.close()

@app.get(f"{settings.API_V1_PREFIX}/expenses/months")
def list_expense_months(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """List all available year-months with expense splits (filtrado pelo usuário logado)"""
    vis = visible_expense_ids_subquery(db, current_user)
    months = db.query(
        func.to_char(ExpenseSplit.due_date, 'YYYY-MM').label('month')
    ).join(Expense, ExpenseSplit.expense_id == Expense.id).filter(
        Expense.id.in_(vis)
    ).distinct().order_by(func.to_char(ExpenseSplit.due_date, 'YYYY-MM').desc()).all()
    return [{"value": m[0], "label": m[0]} for m in months]

@app.get(f"{settings.API_V1_PREFIX}/expenses/filters-for-month")
def get_filters_for_month(month: str = Query(...), db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Get available users and profiles for a specific month"""
    year, month_num = map(int, month.split('-'))
    start_date = date(year, month_num, 1)
    end_date = date(year + 1, 1, 1) if month_num == 12 else date(year, month_num + 1, 1)
    
    expenses_in_month = db.query(Expense.paid_by_user_id, Expense.split_profile_id).join(
        ExpenseSplit, ExpenseSplit.expense_id == Expense.id
    ).filter(ExpenseSplit.due_date >= start_date, ExpenseSplit.due_date < end_date).distinct().all()
    
    user_ids = list(set([e.paid_by_user_id for e in expenses_in_month]))
    profile_ids = list(set([e.split_profile_id for e in expenses_in_month]))
    
    users_list = db.query(User).filter(User.id.in_(user_ids)).all() if user_ids else []
    profiles_list = db.query(SplitProfile).filter(SplitProfile.id.in_(profile_ids)).all() if profile_ids else []
    
    return {
        "users": [{"id": u.id, "name": u.name, "emoji": u.emoji or '👤'} for u in users_list],
        "profiles": [{"id": p.id, "name": p.name, "emoji": p.emoji or '⚖️'} for p in profiles_list]
    }

@app.get(f"{settings.API_V1_PREFIX}/expenses/filters-for-period")
def get_filters_for_period(start_month: str = Query(...), end_month: str = Query(...), db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Get available users and categories for a period"""
    sy, sm = map(int, start_month.split('-'))
    ey, em = map(int, end_month.split('-'))
    start_date = date(sy, sm, 1)
    end_date = date(ey + 1, 1, 1) if em == 12 else date(ey, em + 1, 1)
    
    splits = db.query(ExpenseSplit.user_id, Expense.category_id).join(
        Expense, ExpenseSplit.expense_id == Expense.id
    ).filter(ExpenseSplit.due_date >= start_date, ExpenseSplit.due_date < end_date).distinct().all()
    
    user_ids = list(set([s.user_id for s in splits]))
    cat_ids = list(set([s.category_id for s in splits]))
    
    users_list = db.query(User).filter(User.id.in_(user_ids)).all() if user_ids else []
    cats_list = db.query(Category).filter(Category.id.in_(cat_ids)).all() if cat_ids else []
    
    return {
        "users": [{"id": u.id, "name": u.name, "emoji": u.emoji or '👤'} for u in users_list],
        "categories": [{"id": c.id, "name": c.name, "icon": c.icon or 'hgi:Folder01'} for c in cats_list]
    }

@app.get(f"{settings.API_V1_PREFIX}/expenses")
def list_expenses(
    month: Optional[str] = Query(None, description="Filter by YYYY-MM"),
    skip: int = Query(0, ge=0, description="Paginação: offset"),
    limit: int = Query(500, ge=1, le=1000, description="Paginação: limite"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """List expenses - OTIMIZADO com eager loading e paginação"""
    query = db.query(Expense).options(
        joinedload(Expense.paid_by),
        joinedload(Expense.category),
        joinedload(Expense.split_profile),
        joinedload(Expense.payment_method_rel),
    )

    # Filtro de visibilidade: usuário só vê despesas em que está envolvido
    vis = visible_expense_ids_subquery(db, current_user)
    query = query.filter(Expense.id.in_(vis))
    
    if month:
        year, mon = map(int, month.split('-'))
        start_date, end_date = _month_date_range(year, mon)
        expense_ids_subquery = db.query(ExpenseSplit.expense_id).filter(
            ExpenseSplit.due_date >= start_date,
            ExpenseSplit.due_date < end_date
        ).distinct().subquery()
        query = query.filter(Expense.id.in_(expense_ids_subquery))

    expenses = query.order_by(Expense.expense_date.desc()).offset(skip).limit(limit).all()

    return [{
        "id": e.id,
        "description": e.description,
        "total_amount": float(e.total_amount),
        "installments": e.installments,
        "expense_date": str(e.expense_date),
        "original_date": str(e.original_date) if e.original_date else str(e.expense_date),
        "is_recurring": bool(e.is_recurring),
        **_expense_pm_fields(e),
        "paid_by_user_id": e.paid_by_user_id,
        "paid_by_name": e.paid_by.name,
        "category_id": e.category_id,
        "category_name": e.category.name,
        "category_emoji": e.category.icon,
        "split_profile_id": e.split_profile_id,
        "profile_name": e.split_profile.name,
        "notes": e.notes,
        "created_by_user_id": e.created_by_user_id
    } for e in expenses]

@app.get(f"{settings.API_V1_PREFIX}/expenses/with-splits")
def list_expenses_with_splits(
    month: Optional[str] = Query(None, description="Filter by YYYY-MM"),
    skip: int = Query(0, ge=0, description="Paginação: offset"),
    limit: int = Query(500, ge=1, le=1000, description="Paginação: limite"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """List expenses with their splits - OTIMIZADO"""
    # Filtro de visibilidade
    vis = visible_expense_ids_subquery(db, current_user)

    if month:
        year, mon = map(int, month.split('-'))
        start_date, end_date = _month_date_range(year, mon)
        expense_ids_subquery = db.query(ExpenseSplit.expense_id).filter(
            ExpenseSplit.due_date >= start_date,
            ExpenseSplit.due_date < end_date
        ).distinct().subquery()

        q = db.query(Expense).options(
            joinedload(Expense.paid_by),
            joinedload(Expense.category),
            joinedload(Expense.split_profile),
            joinedload(Expense.payment_method_rel),
        ).filter(Expense.id.in_(expense_ids_subquery)).filter(Expense.id.in_(vis))
        expenses = q.order_by(Expense.expense_date.desc()).offset(skip).limit(limit).all()

        expense_ids = [e.id for e in expenses]
        splits_query = db.query(ExpenseSplit).options(
            joinedload(ExpenseSplit.user)
        ).filter(
            ExpenseSplit.expense_id.in_(expense_ids),
            ExpenseSplit.due_date >= start_date,
            ExpenseSplit.due_date < end_date
        ).all() if expense_ids else []

    else:
        q = db.query(Expense).options(
            joinedload(Expense.paid_by),
            joinedload(Expense.category),
            joinedload(Expense.split_profile),
            joinedload(Expense.payment_method_rel),
        ).filter(Expense.id.in_(vis))
        expenses = q.order_by(Expense.expense_date.desc()).offset(skip).limit(limit).all()
        
        expense_ids = [e.id for e in expenses]
        splits_query = db.query(ExpenseSplit).options(
            joinedload(ExpenseSplit.user)
        ).filter(ExpenseSplit.expense_id.in_(expense_ids)).all() if expense_ids else []
    
    splits_by_expense = {}
    for s in splits_query:
        splits_by_expense.setdefault(s.expense_id, []).append(s)
    
    result = []
    for e in expenses:
        splits = splits_by_expense.get(e.id, [])
        result.append({
            "id": e.id,
            "description": e.description,
            "total_amount": float(e.total_amount),
            "installments": e.installments,
            "expense_date": str(e.expense_date),
            "original_date": str(e.original_date) if e.original_date else str(e.expense_date),
            "is_recurring": bool(e.is_recurring),
            **_expense_pm_fields(e),
            "paid_by_user_id": e.paid_by_user_id,
            "paid_by_name": e.paid_by.name,
            "category_id": e.category_id,
            "category_name": e.category.name,
            "category_emoji": e.category.icon,
            "split_profile_id": e.split_profile_id,
            "profile_name": e.split_profile.name,
            "notes": e.notes,
            "created_by_user_id": e.created_by_user_id,
            "splits": [{
                "id": s.id,
                "user_id": s.user_id,
                "user_name": s.user.name,
                "installment_number": s.installment_number,
                "due_date": str(s.due_date),
                "installment_amount": float(s.installment_amount),
                "user_percentage": float(s.user_percentage) * 100 if s.user_percentage else 0,
                "user_amount": float(s.user_amount),
                "paid_amount": float(s.paid_amount) if s.paid_amount is not None else 0,
                "balance": float(s.balance) if s.balance is not None else 0,
            } for s in splits]
        })
    
    return result

@app.post(f"{settings.API_V1_PREFIX}/expenses")
def create_expense(
    data: ExpenseCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Create new expense"""
    expense_date_obj = date.fromisoformat(data.expense_date)

    original_date = expense_date_obj
    pm_record = db.query(PaymentMethod).filter(PaymentMethod.id == data.payment_method_id).first() if data.payment_method_id else None
    expense_date_obj = _shift_card_date(expense_date_obj, pm_record, today=date.today())

    expense = ExpenseService.create_expense(
        db=db,
        paid_by_user_id=data.paid_by_user_id,
        category_id=data.category_id,
        split_profile_id=data.split_profile_id,
        description=data.description,
        total_amount=Decimal(str(data.total_amount)),
        expense_date=expense_date_obj,
        installments=data.installments,
        notes=data.notes,
        created_by_user_id=current_user.id,
        payment_method_id=data.payment_method_id,
        original_date=original_date
    )
    
    background_tasks.add_task(
        _send_push_bg,
        expense.split_profile_id, current_user.id,
        "💸 Despesa adicionada",
        "{name} adicionou:\n{icon} {desc} - R$ {amt}\n⚖️ {profile}".format(
            name=current_user.name,
            icon=text_icon(expense.category.icon),
            desc=expense.description,
            amt=f"{float(expense.total_amount):.2f}".replace('.', ','),
            profile=expense.split_profile.name if expense.split_profile else '',
        ),
        {"expense_id": str(expense.id), "action": "new_expense"},
        "new",
    )
    return {"id": expense.id, "description": expense.description, "message": "Expense created"}

@app.put(f"{settings.API_V1_PREFIX}/expenses/{{expense_id}}")
def update_expense(
    expense_id: int,
    data: ExpenseCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Update expense - mantém o ID original (UPDATE real)"""
    _ensure_expense_visible(db, expense_id, current_user)
    expense_date_obj = date.fromisoformat(data.expense_date)

    original_date = expense_date_obj
    pm_record = db.query(PaymentMethod).filter(PaymentMethod.id == data.payment_method_id).first() if data.payment_method_id else None
    expense_date_obj = _shift_card_date(expense_date_obj, pm_record, today=date.today())

    # UPDATE real - mantém o ID
    expense = ExpenseService.update_expense(
        db=db,
        expense_id=expense_id,
        paid_by_user_id=data.paid_by_user_id,
        category_id=data.category_id,
        split_profile_id=data.split_profile_id,
        description=data.description,
        total_amount=Decimal(str(data.total_amount)),
        expense_date=expense_date_obj,
        installments=data.installments,
        notes=data.notes,
        updated_by_user_id=current_user.id,
        payment_method_id=data.payment_method_id,
        original_date=original_date
    )
    
    background_tasks.add_task(
        _send_push_bg,
        expense.split_profile_id, current_user.id,
        "✏️ Despesa editada",
        "{name} editou:\n{icon} {desc} - R$ {amt}\n⚖️ {profile}".format(
            name=current_user.name,
            icon=text_icon(expense.category.icon),
            desc=expense.description,
            amt=f"{float(expense.total_amount):.2f}".replace('.', ','),
            profile=expense.split_profile.name if expense.split_profile else '',
        ),
        {"expense_id": str(expense.id), "action": "edit_expense"},
        "edit",
    )
    return {"id": expense.id, "message": "Expense updated"}

@app.delete(f"{settings.API_V1_PREFIX}/expenses/{{expense_id}}")
def delete_expense(expense_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Delete expense"""
    expense = _ensure_expense_visible(db, expense_id, current_user)

    # Salvar info para notificação
    profile_id = expense.split_profile_id
    description = expense.description
    category_icon = text_icon(expense.category.icon)

    ExpenseService.delete_expense(db, expense_id)

    background_tasks.add_task(
        _send_push_bg,
        profile_id, current_user.id,
        "🗑️ Despesa deletada",
        f"{current_user.name} deletou: {category_icon} {description}",
        {"action": "delete_expense"},
        "delete",
    )

    return {"message": "Expense deleted"}


def _add_one_month(d: date) -> date:
    month = d.month + 1
    year = d.year
    if month > 12:
        month = 1
        year += 1
    max_day = calendar.monthrange(year, month)[1]
    return d.replace(year=year, month=month, day=min(d.day, max_day))

@app.post(f"{settings.API_V1_PREFIX}/expenses/{{expense_id}}/postpone")
def postpone_expense(expense_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    expense = _ensure_expense_visible(db, expense_id, current_user)
    expense.expense_date = _add_one_month(expense.expense_date)
    # original_date preserved intentionally — it reflects the real purchase date
    splits = db.query(ExpenseSplit).filter(ExpenseSplit.expense_id == expense_id).all()
    for split in splits:
        split.due_date = _add_one_month(split.due_date)
    db.commit()
    return {"ok": True}


# ============================================================================
# DASHBOARD ENDPOINT - AGREGADO (1 request em vez de 5)
# ============================================================================

@app.get(f"{settings.API_V1_PREFIX}/dashboard")
def get_dashboard(
    month: Optional[str] = Query(None, description="Filter by YYYY-MM"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Endpoint agregado para Dashboard - retorna TUDO em 1 request.
    
    Substitui 5 requests separados:
    - GET /users
    - GET /categories  
    - GET /profiles
    - GET /expenses/with-splits
    - GET /balances
    """
    
    # 1. Users (dados estáticos)
    users_list = db.query(User).filter(User.is_active == True).order_by(User.display_order).all()
    users_data = [{
        "id": u.id,
        "name": u.name,
        "email": u.email,
        "color": u.color or '#3B82F6',
        "emoji": u.emoji or '👤',
        "display_order": u.display_order or 0,
        "is_admin": u.is_admin,
        "preferred_payment_method": u.preferred_payment_method,
        "preferred_balance_method": u.preferred_balance_method,
        "preferred_ipca_location": u.preferred_ipca_location or 1,
        "preferred_split_profile_id": u.preferred_split_profile_id,
        "hidden_category_ids": json.loads(u.hidden_category_ids or '[]'),
    } for u in users_list]

    # 1b. Payment Methods (todos os métodos dos usuários ativos)
    user_ids = [u.id for u in users_list]
    pm_list = db.query(PaymentMethod).filter(
        PaymentMethod.user_id.in_(user_ids)
    ).order_by(PaymentMethod.user_id, PaymentMethod.display_order).all()
    payment_methods_data = [_pm_dict(pm) for pm in pm_list]
    
    # 2. Categories (dados estáticos)
    try:
        cats_list = db.query(Category).filter(Category.is_active == True).order_by(Category.display_order, Category.id).all()
    except Exception:
        cats_list = db.query(Category).filter(Category.is_active == True).order_by(Category.id).all()
    categories_data = [{
        "id": c.id, 
        "name": c.name, 
        "description": c.description, 
        "icon": c.icon, 
        "color": c.color,
        "ipca_category_code": c.ipca_category_code,
        "ipca_category_name": c.ipca_category_name
    } for c in cats_list]
    
    # 3. Profiles (dados estáticos)
    profiles_list = db.query(SplitProfile).options(
        joinedload(SplitProfile.users)
    ).filter(
        SplitProfile.is_active == True
    ).order_by(SplitProfile.display_order).all()
    profiles_data = [{
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "emoji": p.emoji or '⚖️',
        "display_order": p.display_order or 0,
        "users": [{"user_id": u.user_id, "percentage": float(u.percentage)} for u in p.users]
    } for p in profiles_list]
    
    # 4. Expenses with splits (dados dinâmicos filtrados por mês + visibilidade)
    # Filtro de visibilidade: usuário só vê despesas em que está envolvido
    vis = visible_expense_ids_subquery(db, current_user)

    dash_start_date = dash_end_date = None
    if month:
        dash_year, dash_mon = map(int, month.split('-'))
        dash_start_date, dash_end_date = _month_date_range(dash_year, dash_mon)
        expense_ids_subquery = db.query(ExpenseSplit.expense_id).filter(
            ExpenseSplit.due_date >= dash_start_date,
            ExpenseSplit.due_date < dash_end_date
        ).distinct().subquery()

        q = db.query(Expense).options(
            joinedload(Expense.paid_by),
            joinedload(Expense.category),
            joinedload(Expense.split_profile),
            joinedload(Expense.payment_method_rel),
        ).filter(Expense.id.in_(expense_ids_subquery)).filter(Expense.id.in_(vis))
        expenses_query = q.order_by(Expense.expense_date.desc()).all()

        expense_ids = [e.id for e in expenses_query]
        splits_query = db.query(ExpenseSplit).options(
            joinedload(ExpenseSplit.user)
        ).filter(
            ExpenseSplit.expense_id.in_(expense_ids),
            ExpenseSplit.due_date >= dash_start_date,
            ExpenseSplit.due_date < dash_end_date
        ).all() if expense_ids else []
    else:
        q = db.query(Expense).options(
            joinedload(Expense.paid_by),
            joinedload(Expense.category),
            joinedload(Expense.split_profile),
            joinedload(Expense.payment_method_rel),
        ).filter(Expense.id.in_(vis))
        expenses_query = q.order_by(Expense.expense_date.desc()).limit(500).all()

        expense_ids = [e.id for e in expenses_query]
        splits_query = db.query(ExpenseSplit).options(
            joinedload(ExpenseSplit.user)
        ).filter(ExpenseSplit.expense_id.in_(expense_ids)).all() if expense_ids else []
    
    # Agrupar splits por expense_id
    splits_by_expense = {}
    for s in splits_query:
        if s.expense_id not in splits_by_expense:
            splits_by_expense[s.expense_id] = []
        splits_by_expense[s.expense_id].append(s)
    
    expenses_data = []
    for e in expenses_query:
        splits = splits_by_expense.get(e.id, [])
        expenses_data.append({
            "id": e.id,
            "description": e.description,
            "total_amount": float(e.total_amount),
            "installments": e.installments,
            "expense_date": str(e.expense_date),
            "original_date": str(e.original_date) if e.original_date else str(e.expense_date),
            "is_recurring": bool(e.is_recurring),
            **_expense_pm_fields(e),
            "paid_by_user_id": e.paid_by_user_id,
            "paid_by_name": e.paid_by.name,
            "category_id": e.category_id,
            "category_name": e.category.name,
            "category_emoji": e.category.icon,
            "split_profile_id": e.split_profile_id,
            "profile_name": e.split_profile.name,
            "notes": e.notes,
            "created_by_user_id": e.created_by_user_id,
            "splits": [{
                "id": s.id,
                "user_id": s.user_id,
                "user_name": s.user.name,
                "installment_number": s.installment_number,
                "due_date": str(s.due_date),
                "installment_amount": float(s.installment_amount),
                "user_percentage": float(s.user_percentage) * 100 if s.user_percentage else 0,
                "user_amount": float(s.user_amount),
                "paid_amount": float(s.paid_amount) if s.paid_amount is not None else 0,
                "balance": float(s.balance) if s.balance is not None else 0,
            } for s in splits]
        })
    
    # 5. Balances — 1 query com GROUP BY em vez de N queries (uma por usuário)
    bal_q = db.query(
        ExpenseSplit.user_id,
        func.coalesce(func.sum(ExpenseSplit.balance), 0).label('balance'),
        func.coalesce(func.sum(ExpenseSplit.paid_amount), 0).label('total_paid'),
        func.coalesce(func.sum(ExpenseSplit.user_amount), 0).label('total_owed')
    )
    if dash_start_date:
        bal_q = bal_q.filter(
            ExpenseSplit.due_date >= dash_start_date,
            ExpenseSplit.due_date < dash_end_date
        )
    bal_by_user = {row.user_id: row for row in bal_q.group_by(ExpenseSplit.user_id).all()}

    balances_data = []
    for user in users_list:
        row = bal_by_user.get(user.id)
        balance = float(row.balance) if row else 0.0
        balances_data.append({
            "user_id": user.id,
            "user_name": user.name,
            "balance": balance,
            "to_receive": balance if balance > 0 else 0,
            "to_pay": -balance if balance < 0 else 0,
            "total_paid": float(row.total_paid) if row else 0.0,
            "total_owed": float(row.total_owed) if row else 0.0
        })
    
    # 6. Totais pré-calculados
    totals = {
        "period": sum(float(e["total_amount"]) for e in expenses_data) if not month else 0,
        "by_category": {},
        "by_user": {}
    }
    
    # Calcular total do período baseado nas parcelas (não no total das despesas)
    if month:
        period_total = 0
        seen_installments = set()
        
        for expense in expenses_data:
            for split in expense["splits"]:
                split_date = split["due_date"]
                if split_date.startswith(month):
                    key = f"{expense['id']}-{split['installment_number']}"
                    if key not in seen_installments:
                        seen_installments.add(key)
                        period_total += split["installment_amount"]
        
        totals["period"] = period_total
    
    return {
        "users": users_data,
        "categories": categories_data,
        "profiles": profiles_data,
        "payment_methods": payment_methods_data,
        "expenses": expenses_data,
        "balances": balances_data,
        "totals": totals,
        "current_user_id": current_user.id
    }


@app.get(f"{settings.API_V1_PREFIX}/balances")
def get_balances(
    month: Optional[str] = Query(None, description="Filter by YYYY-MM"),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user)
):
    """
    Get balances — 1 query GROUP BY em vez de N queries (uma por usuário)
    """
    users = db.query(User).filter(User.is_active == True).all()

    bal_q = db.query(
        ExpenseSplit.user_id,
        func.coalesce(func.sum(ExpenseSplit.balance), 0).label('balance'),
        func.coalesce(func.sum(ExpenseSplit.paid_amount), 0).label('total_paid'),
        func.coalesce(func.sum(ExpenseSplit.user_amount), 0).label('total_owed')
    )
    if month:
        year, mon = map(int, month.split('-'))
        start_date, end_date = _month_date_range(year, mon)
        bal_q = bal_q.filter(
            ExpenseSplit.due_date >= start_date,
            ExpenseSplit.due_date < end_date
        )
    bal_by_user = {row.user_id: row for row in bal_q.group_by(ExpenseSplit.user_id).all()}

    balances = []
    for user in users:
        row = bal_by_user.get(user.id)
        balance = float(row.balance) if row else 0.0
        balances.append({
            "user_id": user.id,
            "user_name": user.name,
            "balance": balance,
            "to_receive": balance if balance > 0 else 0,
            "to_pay": -balance if balance < 0 else 0,
            "total_paid": float(row.total_paid) if row else 0.0,
            "total_owed": float(row.total_owed) if row else 0.0
        })

    return balances

@app.get(f"{settings.API_V1_PREFIX}/expenses/{{expense_id}}/splits")
def get_expense_splits(expense_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Get splits for an expense"""
    splits = db.query(ExpenseSplit).options(joinedload(ExpenseSplit.user)).filter(ExpenseSplit.expense_id == expense_id).all()
    return [{
        "id": s.id,
        "user_id": s.user_id,
        "user_name": s.user.name,
        "installment_number": s.installment_number,
        "due_date": str(s.due_date),
        "installment_amount": float(s.installment_amount),
        "user_percentage": float(s.user_percentage) * 100 if s.user_percentage else 0,
        "user_amount": float(s.user_amount),
        "paid_amount": float(s.paid_amount) if s.paid_amount is not None else 0,
        "balance": float(s.balance) if s.balance is not None else 0,
    } for s in splits]


# ============================================================================
# DEBUG ENDPOINTS - NOTIFICAÇÕES PUSH
# ============================================================================

@app.get(f"{settings.API_V1_PREFIX}/debug/tokens")
def debug_list_tokens(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Lista todos os tokens registrados (apenas admin)"""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only")
    
    tokens = db.query(DeviceToken).all()
    users = {u.id: u.name for u in db.query(User).all()}
    
    return [
        {
            "id": t.id,
            "user_id": t.user_id,
            "user_name": users.get(t.user_id, "?"),
            "token": t.token[:30] + "..." if len(t.token) > 30 else t.token,
            "token_full": t.token,
            "created_at": str(t.created_at),
            "updated_at": str(t.updated_at)
        }
        for t in tokens
    ]


@app.get(f"{settings.API_V1_PREFIX}/debug/my-tokens")
def debug_my_tokens(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Lista tokens do usuário atual"""
    tokens = db.query(DeviceToken).filter(DeviceToken.user_id == current_user.id).all()
    
    return {
        "user_id": current_user.id,
        "user_name": current_user.name,
        "token_count": len(tokens),
        "tokens": [
            {
                "id": t.id,
                "token": t.token[:40] + "...",
                "created_at": str(t.created_at)
            }
            for t in tokens
        ]
    }


@app.post(f"{settings.API_V1_PREFIX}/debug/test-push")
def debug_test_push(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Envia notificação de teste para TODOS os outros usuários"""
    try:
        # Buscar todos os tokens EXCETO do usuário atual
        tokens = db.query(DeviceToken).filter(
            DeviceToken.user_id != current_user.id
        ).all()
        
        if not tokens:
            return {
                "success": False,
                "message": "Nenhum token de outros usuários encontrado",
                "debug": {
                    "current_user_id": current_user.id,
                    "current_user_name": current_user.name
                }
            }
        
        token_list = [t.token for t in tokens]
        
        result = FirebaseService.send_push(
            tokens=token_list,
            title="🧪 TESTE de Notificação",
            body=f"Enviado por {current_user.name} às {datetime.now().strftime('%H:%M:%S')}",
            data={"action": "test", "sender": current_user.name}
        )
        
        return {
            "success": True,
            "message": f"Push enviado para {len(token_list)} dispositivos",
            "result": result,
            "tokens_sent_to": [t.token[:30] + "..." for t in tokens]
        }
        
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "error_type": type(e).__name__
        }


@app.post(f"{settings.API_V1_PREFIX}/debug/test-push-self")
def debug_test_push_self(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Envia notificação de teste para o PRÓPRIO usuário"""
    try:
        # Buscar tokens do usuário atual
        tokens = db.query(DeviceToken).filter(
            DeviceToken.user_id == current_user.id
        ).all()
        
        if not tokens:
            return {
                "success": False,
                "message": "Você não tem nenhum token registrado!",
                "help": "Habilite as notificações no app primeiro"
            }
        
        token_list = [t.token for t in tokens]
        
        result = FirebaseService.send_push(
            tokens=token_list,
            title="🎉 Auto-Teste Funcionou!",
            body=f"Notificação recebida às {datetime.now().strftime('%H:%M:%S')}",
            data={"action": "self_test"}
        )
        
        return {
            "success": True,
            "message": f"Push enviado para {len(token_list)} de seus dispositivos",
            "result": result
        }
        
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "error_type": type(e).__name__
        }



# ============================================================================
# NOTIFICATION PREFERENCES
# ============================================================================

@app.get(f"{settings.API_V1_PREFIX}/notification-preferences")
def get_notification_preferences(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get notification preferences for current user"""
    from models import NotificationPreferences
    
    prefs = db.query(NotificationPreferences).filter(
        NotificationPreferences.user_id == current_user.id
    ).first()
    
    if not prefs:
        # Retornar defaults se não existir
        return {
            "notify_new_expense": True,
            "notify_edit_expense": False,
            "notify_delete_expense": False,
            "notify_reminders": True,
            "reminder_time": "09:00"
        }
    
    return {
        "notify_new_expense": prefs.notify_new_expense,
        "notify_edit_expense": prefs.notify_edit_expense,
        "notify_delete_expense": prefs.notify_delete_expense,
        "notify_reminders": prefs.notify_reminders,
        "reminder_time": prefs.reminder_time
    }


@app.put(f"{settings.API_V1_PREFIX}/notification-preferences")
def update_notification_preferences(
    data: NotificationPreferencesUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Update notification preferences for current user"""
    from models import NotificationPreferences
    
    prefs = db.query(NotificationPreferences).filter(
        NotificationPreferences.user_id == current_user.id
    ).first()
    
    if not prefs:
        # Criar se não existir
        prefs = NotificationPreferences(
            user_id=current_user.id,
            notify_new_expense=data.notify_new_expense,
            notify_edit_expense=data.notify_edit_expense,
            notify_delete_expense=data.notify_delete_expense,
            notify_reminders=data.notify_reminders,
            reminder_time=data.reminder_time
        )
        db.add(prefs)
    else:
        # Atualizar existente
        prefs.notify_new_expense = data.notify_new_expense
        prefs.notify_edit_expense = data.notify_edit_expense
        prefs.notify_delete_expense = data.notify_delete_expense
        prefs.notify_reminders = data.notify_reminders
        prefs.reminder_time = data.reminder_time
    
    db.commit()
    
    return {"message": "Preferences updated"}


@app.get(f"{settings.API_V1_PREFIX}/debug/firebase-status")
def debug_firebase_status():
    """Verifica status do Firebase Admin SDK"""
    return {
        "firebase_initialized": FirebaseService._app is not None,
        "project_id": FirebaseService._app.project_id if FirebaseService._app else None
    }


@app.get(f"{settings.API_V1_PREFIX}/debug/cross-user-check")
def debug_cross_user_check(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Diagnóstico completo de por que notificações cross-user não funcionam
    """
    try:
        result = {
            "current_user": {
                "id": current_user.id,
                "name": current_user.name
            },
            "profiles": [],
            "all_tokens": [],
            "diagnosis": []
        }
        
        # 1. Buscar todos os perfis onde o usuário atual está
        my_profiles = db.query(SplitProfileUser).filter(
            SplitProfileUser.user_id == current_user.id
        ).all()
        
        if not my_profiles:
            result["diagnosis"].append("❌ Você não está em nenhum perfil de divisão!")
            return result
        
        # 2. Para cada perfil, verificar quem mais está nele — batch load para evitar N+1
        profile_ids = [mp.profile_id for mp in my_profiles]
        profiles_map = {p.id: p for p in db.query(SplitProfile).filter(SplitProfile.id.in_(profile_ids)).all()}

        other_pus = db.query(SplitProfileUser).filter(
            SplitProfileUser.profile_id.in_(profile_ids),
            SplitProfileUser.user_id != current_user.id
        ).all()
        other_user_ids = list({ou.user_id for ou in other_pus})
        users_map = {u.id: u for u in db.query(User).filter(User.id.in_(other_user_ids)).all()}
        tokens_by_user: dict = {}
        for t in db.query(DeviceToken).filter(DeviceToken.user_id.in_(other_user_ids)).all():
            tokens_by_user.setdefault(t.user_id, []).append(t)

        for mp in my_profiles:
            profile = profiles_map.get(mp.profile_id)
            other_users_in_profile = [ou for ou in other_pus if ou.profile_id == mp.profile_id]

            profile_info = {
                "profile_id": mp.profile_id,
                "profile_name": profile.name if profile else "?",
                "other_users": []
            }

            for ou in other_users_in_profile:
                user = users_map.get(ou.user_id)
                tkns = tokens_by_user.get(ou.user_id, [])
                profile_info["other_users"].append({
                    "user_id": ou.user_id,
                    "user_name": user.name if user else "?",
                    "token_count": len(tkns),
                    "tokens": [t.token[:30] + "..." for t in tkns]
                })

            if not other_users_in_profile:
                result["diagnosis"].append(f"⚠️ Perfil '{profile.name if profile else '?'}': Você é o único usuário!")
            else:
                users_with_tokens = sum(1 for u in profile_info["other_users"] if u["token_count"] > 0)
                users_without_tokens = sum(1 for u in profile_info["other_users"] if u["token_count"] == 0)

                if users_without_tokens > 0:
                    names = [u["user_name"] for u in profile_info["other_users"] if u["token_count"] == 0]
                    result["diagnosis"].append(
                        f"⚠️ Perfil '{profile.name if profile else '?'}': {', '.join(names)} não tem token registrado!"
                    )

                if users_with_tokens > 0:
                    result["diagnosis"].append(
                        f"✅ Perfil '{profile.name if profile else '?'}': {users_with_tokens} usuário(s) podem receber push"
                    )

            result["profiles"].append(profile_info)

        # 3. Listar todos os tokens no sistema — batch load user names
        all_tokens = db.query(DeviceToken).all()
        all_token_user_ids = list({t.user_id for t in all_tokens})
        all_users_map = {u.id: u for u in db.query(User).filter(User.id.in_(all_token_user_ids)).all()}
        for t in all_tokens:
            user = all_users_map.get(t.user_id)
            result["all_tokens"].append({
                "user_id": t.user_id,
                "user_name": user.name if user else "?",
                "token": t.token[:30] + "...",
                "is_current_user": t.user_id == current_user.id
            })
        
        # 4. Resumo final
        if not result["diagnosis"]:
            result["diagnosis"].append("✅ Tudo parece OK! Verifique os logs do servidor ao criar despesa.")
        
        return result
        
    except Exception as e:
        import traceback
        return {
            "error": str(e),
            "traceback": traceback.format_exc(),
            "current_user_id": current_user.id if current_user else None
        }

# ============================================================================
# TARGET ENDPOINTS
# ============================================================================

def _target_dict(t: Target) -> dict:
    return {
        "id": t.id,
        "user_id": t.user_id,
        "name": t.name,
        "emoji": t.emoji,
        "monthly_amount": float(t.monthly_amount),
        "category_ids": json.loads(t.category_ids) if t.category_ids else [],
        "payment_methods": json.loads(t.payment_methods) if t.payment_methods else [],
        "display_mode": t.display_mode,
        "ticket_months": t.ticket_months,
        "sort_order": t.sort_order,
    }

@app.get(f"{settings.API_V1_PREFIX}/targets")
def list_targets(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """List targets for the current user, ordered by sort_order.

    Sem cache em memória: com múltiplos workers, a invalidação pós-edição só
    atinge um worker — o usuário veria o target antigo logo após salvar.
    """
    targets = db.query(Target).filter(
        Target.user_id == current_user.id, Target.is_active == True
    ).order_by(Target.sort_order).all()
    return [_target_dict(t) for t in targets]

@app.post(f"{settings.API_V1_PREFIX}/targets")
def create_target(data: TargetCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Create a new target for the current user."""
    max_order = db.query(func.max(Target.sort_order)).filter(Target.user_id == current_user.id).scalar() or 0
    target = Target(
        user_id=current_user.id,
        name=data.name,
        emoji=data.emoji,
        monthly_amount=Decimal(str(data.monthly_amount)),
        category_ids=json.dumps(data.category_ids) if data.category_ids else None,
        payment_methods=json.dumps(data.payment_methods) if data.payment_methods else None,
        display_mode=data.display_mode,
        ticket_months=data.ticket_months,
        sort_order=max_order + 1,
    )
    db.add(target)
    db.commit()
    db.refresh(target)
    return _target_dict(target)

@app.put(f"{settings.API_V1_PREFIX}/targets/{{target_id}}")
def update_target(target_id: int, data: TargetCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Update a target (owner only)."""
    target = db.query(Target).filter(Target.id == target_id, Target.user_id == current_user.id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
    target.name = data.name
    target.emoji = data.emoji
    target.monthly_amount = Decimal(str(data.monthly_amount))
    target.category_ids = json.dumps(data.category_ids) if data.category_ids else None
    target.payment_methods = json.dumps(data.payment_methods) if data.payment_methods else None
    target.display_mode = data.display_mode
    target.ticket_months = data.ticket_months
    db.commit()
    return _target_dict(target)

@app.delete(f"{settings.API_V1_PREFIX}/targets/{{target_id}}")
def delete_target(target_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Delete (soft) a target (owner only)."""
    target = db.query(Target).filter(Target.id == target_id, Target.user_id == current_user.id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
    db.delete(target)
    db.commit()
    return {"message": "Target deleted"}

@app.put(f"{settings.API_V1_PREFIX}/targets/{{target_id}}/reorder")
def reorder_target(target_id: int, data: dict, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Update sort_order of a target (owner only)."""
    target = db.query(Target).filter(Target.id == target_id, Target.user_id == current_user.id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
    target.sort_order = data.get("sort_order", 0)
    db.commit()
    return {"message": "Reordered"}

@app.get(f"{settings.API_V1_PREFIX}/targets/{{target_id}}/stats")
def get_target_stats(
    target_id: int,
    month: str = Query(..., description="Current month YYYY-MM"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Calculates inflation-adjusted avg ticket for a target.
    Returns:
      avg_ticket_adj: float — avg spend per transaction (adj) over last ticket_months
      times_left: float | None — how many more transactions fit in remaining budget
      remaining: float — target - spent this month
      spent: float — amount spent this month in target categories
    """
    from sqlalchemy import text
    from collections import defaultdict

    target = db.query(Target).filter(Target.id == target_id, Target.user_id == current_user.id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")

    cat_ids = set(json.loads(target.category_ids)) if target.category_ids else set()
    pm_filter_list = json.loads(target.payment_methods) if target.payment_methods else []
    current_year, current_mon = map(int, month.split('-'))

    # ── 1. Get available IPCA months for this location ──
    user_d1c = current_user.preferred_ipca_location or 1
    ipca_months_raw = db.execute(text(
        'SELECT DISTINCT "D3C" FROM ipca WHERE "D1C" = :d1c AND "D2C" = 63 AND "V" IS NOT NULL ORDER BY "D3C" DESC'
    ), {"d1c": user_d1c}).fetchall()
    available_ipca_months = {row[0] for row in ipca_months_raw}  # set of YYYYMM ints

    # ── 2. Build history months — only months that have IPCA data, going back ticket_months ──
    history_months = []
    y, m = current_year, current_mon
    attempts = 0
    while len(history_months) < target.ticket_months and attempts < 120:
        m -= 1
        if m == 0:
            m = 12; y -= 1
        attempts += 1
        month_int = y * 100 + m
        if month_int in available_ipca_months:
            history_months.append(month_int)

    all_months_needed = history_months + [current_year * 100 + current_mon]

    # ── 2. Fetch expense splits for those months ──
    cat_filter = ""
    pm_sql_filter = ""
    params: dict = {"uid": current_user.id}
    if cat_ids:
        cat_filter = f"AND e.category_id = ANY(:cats)"
        params["cats"] = list(cat_ids)
    if pm_filter_list:
        pm_sql_filter = "AND e.payment_method_id = ANY(:pms)"
        params["pms"] = pm_filter_list

    rows = db.execute(text(f"""
        SELECT es.user_amount, es.due_date, e.category_id, c.ipca_category_code,
               COALESCE(es.user_percentage, 1.0) as user_pct
        FROM expense_splits es
        JOIN expenses e ON es.expense_id = e.id
        JOIN categories c ON e.category_id = c.id
        WHERE es.user_id = :uid
          AND (EXTRACT(YEAR FROM es.due_date)*100 + EXTRACT(MONTH FROM es.due_date)) = ANY(:months)
          {cat_filter}
          {pm_sql_filter}
        ORDER BY es.due_date
    """), {**params, "months": all_months_needed}).fetchall()

    if not rows:
        return {"avg_ticket_adj": None, "times_left": None, "remaining": float(target.monthly_amount), "spent": 0.0}

    # ── 3. Fetch IPCA rates (D2C=63 monthly, localidade do usuário) ──
    unique_codes = {r[3] for r in rows if r[3]}
    ipca_dict: dict = {}
    if unique_codes:
        ipca_rows = db.execute(text("""
            SELECT "D4C", "D3C", "V" FROM ipca
            WHERE "D1C" = :d1c AND "D2C" = 63 AND "V" IS NOT NULL
              AND "D4C" = ANY(:codes)
        """), {"d1c": user_d1c, "codes": list(unique_codes)}).fetchall()
        ipca_dict = {(r[0], r[1]): float(r[2]) for r in ipca_rows}

    # v_accum[code][month_int] = IPCA acumulado (composto) dos meses APÓS month_int, em %
    max_month_int = current_year * 100 + current_mon
    v_accum_cache: dict = {}
    for code in unique_codes:
        factor = 1.0
        v_accum_cache[code] = {}
        for m_int in sorted(all_months_needed, reverse=True):
            v_accum_cache[code][m_int] = (factor - 1) * 100
            factor *= 1 + ipca_dict.get((code, m_int), 0.0) / 100

    # ── 4. Compute spent (current month) and history transactions ──
    current_month_int = current_year * 100 + current_mon
    spent_nominal = 0.0
    history_adj_amounts = []
    history_adj_by_date: dict = {}   # date → total adj (for ticket_day)

    for user_amount, due_date, category_id, ipca_code, user_pct in rows:
        m_int = due_date.year * 100 + due_date.month
        v_accum = v_accum_cache.get(ipca_code, {}).get(m_int, 0.0) if ipca_code else 0.0
        adj = float(user_amount) * (1 + v_accum / 100)

        if m_int == current_month_int:
            spent_nominal += float(user_amount)
        else:
            history_adj_amounts.append(adj)
            history_adj_by_date[due_date] = history_adj_by_date.get(due_date, 0.0) + adj

    # ── 5. Avg ticket (per-transaction or per-day depending on mode) ──
    avg_ticket_adj = None
    times_left = None
    remaining = float(target.monthly_amount) - spent_nominal

    if target.display_mode == 'ticket_day':
        # ticket/day = total adj spend in history / distinct days
        if history_adj_by_date:
            total_adj = sum(history_adj_by_date.values())
            distinct_days = len(history_adj_by_date)
            avg_ticket_adj = round(total_adj / distinct_days, 2)
            if avg_ticket_adj > 0 and remaining > 0:
                times_left = round(remaining / avg_ticket_adj, 1)
            else:
                times_left = 0.0
    else:
        # ticket = total adj spend / number of transactions
        if history_adj_amounts:
            avg_ticket_adj = round(sum(history_adj_amounts) / len(history_adj_amounts), 2)
            if avg_ticket_adj > 0 and remaining > 0:
                times_left = round(remaining / avg_ticket_adj, 1)
            else:
                times_left = 0.0

    return {
        "avg_ticket_adj": avg_ticket_adj,
        "times_left": times_left,
        "remaining": round(remaining, 2),
        "spent": round(spent_nominal, 2),
    }


# ============================================================================
# INCOME ENDPOINTS
# ============================================================================

def _income_dict(inc: Income) -> dict:
    return {
        "id":          inc.id,
        "description": inc.description,
        "amount":      float(inc.amount),
        "income_date": inc.income_date.isoformat(),
        "notes":       inc.notes,
        "user_id":     inc.user_id,
        "user_name":   inc.user.name if inc.user else None,
        "user_emoji":  inc.user.emoji if inc.user else "👤",
        "created_at":  inc.created_at.isoformat() if inc.created_at else None,
    }

@app.get(f"{settings.API_V1_PREFIX}/income/months")
def list_income_months(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    from sqlalchemy import func as sqlfunc, extract
    rows = db.query(
        sqlfunc.to_char(Income.income_date, 'YYYY-MM').label('month')
    ).distinct().order_by(sqlfunc.to_char(Income.income_date, 'YYYY-MM').desc()).all()
    result = []
    for r in rows:
        y, m = r.month.split('-')
        d = date(int(y), int(m), 1)
        label = d.strftime('%b/%y').capitalize()
        result.append({"value": r.month, "label": label})
    return result

@app.get(f"{settings.API_V1_PREFIX}/income")
def list_income(
    month: Optional[str] = Query(None, description="YYYY-MM"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    q = db.query(Income).filter(Income.user_id == current_user.id)
    if month:
        try:
            y, m = int(month[:4]), int(month[5:7])
            from sqlalchemy import extract
            q = q.filter(extract('year', Income.income_date) == y,
                         extract('month', Income.income_date) == m)
        except Exception:
            pass
    items = q.order_by(Income.income_date.desc(), Income.id.desc()).all()
    return [_income_dict(i) for i in items]

@app.post(f"{settings.API_V1_PREFIX}/income", status_code=201)
def create_income(data: IncomeCreate, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    inc = Income(
        description=data.description,
        amount=data.amount,
        income_date=date.fromisoformat(data.income_date),
        notes=data.notes,
        user_id=data.user_id,
    )
    db.add(inc)
    db.commit()
    db.refresh(inc)
    return _income_dict(inc)

@app.put(f"{settings.API_V1_PREFIX}/income/{{income_id}}")
def update_income(income_id: int, data: IncomeUpdate, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    inc = db.query(Income).filter(Income.id == income_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Income not found")
    if data.description is not None: inc.description = data.description
    if data.amount      is not None: inc.amount      = data.amount
    if data.income_date is not None: inc.income_date = date.fromisoformat(data.income_date)
    if data.user_id     is not None: inc.user_id     = data.user_id
    inc.notes = data.notes or None  # always update; empty string → None
    db.commit()
    db.refresh(inc)
    return _income_dict(inc)

@app.delete(f"{settings.API_V1_PREFIX}/income/{{income_id}}")
def delete_income(income_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    inc = db.query(Income).filter(Income.id == income_id).first()
    if not inc:
        raise HTTPException(status_code=404, detail="Income not found")
    db.delete(inc)
    db.commit()
    return {"ok": True}

# ============================================================================
# INVESTIMENTOS (CDB % do CDI) — IR regressivo, ordem de resgate do banco, IPCA
# ============================================================================

INVESTMENT_TYPES = ("CDB",)
_IPCA_BRASIL, _IPCA_VAR_MENSAL, _IPCA_INDICE_GERAL = 1, 63, 7169


def _today_brt() -> date:
    return (datetime.utcnow() - timedelta(hours=3)).date()


class InvestmentIn(BaseModel):
    investment_type: str = "CDB"
    institution: str
    institution_icon: Optional[str] = None
    cdi_pct: float
    amount: float
    application_date: str
    maturity_date: Optional[str] = None
    notes: Optional[str] = None


class InvestmentWithdrawalIn(BaseModel):
    investment_type: str = "CDB"
    institution: str
    amount: float
    withdrawal_date: str


def _parse_past_date(value: str, label: str) -> date:
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{label} inválida.")
    if d > _today_brt():
        raise HTTPException(status_code=422, detail=f"{label} não pode ser futura.")
    return d


def _investment_inputs(db: Session, user_id: int):
    apps = db.query(Investment).filter(Investment.user_id == user_id).all()
    wds = db.query(InvestmentWithdrawal).filter(InvestmentWithdrawal.user_id == user_id).all()
    rates = [(r.investment_type, r.min_days, r.max_days, float(r.rate))
             for r in db.query(IrTaxRate).order_by(IrTaxRate.investment_type, IrTaxRate.min_days).all()]
    selic = {}
    if apps:
        first = min(a.application_date for a in apps)
        selic = {r.date: float(r.rate) for r in db.query(SelicDaily).filter(SelicDaily.date >= first).all()}
    ipca = {int(r[0]): float(r[1]) for r in db.execute(text(
        'SELECT "D3C", "V" FROM ipca WHERE "D1C" = :loc AND "D2C" = :var AND "D4C" = :cat AND "V" IS NOT NULL'
    ), {"loc": _IPCA_BRASIL, "var": _IPCA_VAR_MENSAL, "cat": _IPCA_INDICE_GERAL}).fetchall()}
    return apps, wds, rates, selic, ipca


def _app_input(a: Investment) -> dict:
    return {"id": a.id, "investment_type": a.investment_type, "cdi_pct": float(a.cdi_pct),
            "amount": float(a.amount), "application_date": a.application_date, "maturity_date": a.maturity_date}


def _wd_input(w: InvestmentWithdrawal) -> dict:
    return {"id": w.id, "amount": float(w.amount), "withdrawal_date": w.withdrawal_date}


@app.get(f"{settings.API_V1_PREFIX}/investments/summary")
def investments_summary(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    apps, wds, rates, selic, ipca = _investment_inputs(db, current_user.id)
    today = _today_brt()

    pools: dict = {}
    for a in apps:
        pools.setdefault((a.investment_type, a.institution), {"apps": [], "wds": []})["apps"].append(a)
    for w in wds:
        pools.setdefault((w.investment_type, w.institution), {"apps": [], "wds": []})["wds"].append(w)

    # "available": rendimento líquido real (acima do IPCA) do último mês com IPCA divulgado.
    last_ipca = max(ipca) if ipca else None
    if last_ipca:
        ly, lm = divmod(last_ipca, 100)
        last_key = f"{ly}-{lm:02d}"
    sections: dict = {}
    all_months = []
    for (inv_type, inst), p in sorted(pools.items(), key=lambda kv: (kv[0][0], kv[0][1].lower())):
        res = investment_service.simulate_pool([_app_input(a) for a in p["apps"]],
                                               [_wd_input(w) for w in p["wds"]], selic, ipca, rates, today)
        all_months.append(res["months"])
        calc = {c["id"]: c for c in res["applications"]}
        applications = [{
            "id": a.id, "cdi_pct": float(a.cdi_pct), "amount": float(a.amount),
            "application_date": a.application_date.isoformat(), "notes": a.notes,
            "maturity_date": a.maturity_date.isoformat() if a.maturity_date else None,
            "institution_icon": a.institution_icon, **calc[a.id],
        } for a in sorted(p["apps"], key=lambda a: (a.application_date, a.id))]
        withdrawals = [{
            "id": w.id, "amount": float(w.amount), "withdrawal_date": w.withdrawal_date.isoformat(),
            **res["withdrawals"].get(w.id, {"gross": 0.0, "ir": 0.0, "iof": 0.0, "net": 0.0}),
        } for w in sorted(p["wds"], key=lambda w: (w.withdrawal_date, w.id), reverse=True)]
        started = [c for c in applications if c["started"]]
        available = var_net = 0.0
        if last_ipca:
            # Ganho líquido real da instituição: rendimento acima do IPCA (meses com IPCA) − todos os resgates,
            # inclusive os feitos depois do último IPCA (já saem da reserva acumulada)
            var_net = sum(m["above_inflation"] for m in res["months"]) - sum(float(w.amount) for w in p["wds"])
            available = next((m["above_inflation"] for m in res["months"] if m["month"] == last_key), 0.0)
        icon = next((a.institution_icon for a in sorted(p["apps"], key=lambda a: a.id, reverse=True)
                     if a.institution_icon), None)
        sections.setdefault(inv_type, []).append({
            "institution": inst,
            "institution_icon": icon,
            "applied": sum(c["basis"] for c in started),
            "gross_value": sum(c["gross_value"] for c in started),
            "gain": sum(c["gain"] for c in started),
            "ir": sum(c["ir"] for c in started),
            "iof": sum(c["iof"] for c in started),
            "net_value": sum(c["net_value"] for c in started),
            "available": available,
            "var_net": var_net,
            "applications": applications,
            "withdrawals": withdrawals,
        })

    months = investment_service.merge_months(all_months)
    for m in months:
        m["selic"] = investment_service.month_selic(selic, m["month"])
    last_selic = db.query(SelicDaily).order_by(SelicDaily.date.desc()).first()
    return {
        "today": today.isoformat(),
        "types": list(INVESTMENT_TYPES),
        "sections": [{
            "investment_type": t,
            "institutions": insts,
            "applied": sum(i["applied"] for i in insts),
            "net_value": sum(i["net_value"] for i in insts),
            "available": sum(i["available"] for i in insts),
        } for t, insts in sections.items()],
        "months": months,
        "available": sum(i["available"] for insts in sections.values() for i in insts),
        "ir_rates": [{"investment_type": t, "min_days": mn, "max_days": mx, "rate": r} for t, mn, mx, r in rates],
        "selic_last_date": last_selic.date.isoformat() if last_selic else None,
        "selic_last_annual": round(((1 + float(last_selic.rate) / 100) ** 252 - 1) * 100, 2) if last_selic else None,
        "ipca_last_month": f"{max(ipca) // 100}-{max(ipca) % 100:02d}" if ipca else None,
        "available_month": last_key if last_ipca else None,
        # IPCA acumulado nos últimos 12 meses divulgados (composto)
        "ipca_12m": (math.prod(1 + ipca[k] / 100 for k in sorted(ipca)[-12:]) - 1) * 100 if len(ipca) >= 12 else None,
    }


def _validate_investment(data: InvestmentIn) -> tuple:
    if data.investment_type not in INVESTMENT_TYPES:
        raise HTTPException(status_code=422, detail="Tipo de investimento não suportado.")
    if not data.institution.strip():
        raise HTTPException(status_code=422, detail="Informe a instituição.")
    if data.amount <= 0 or data.cdi_pct <= 0:
        raise HTTPException(status_code=422, detail="Valor e % do CDI devem ser positivos.")
    d = _parse_past_date(data.application_date, "Data da aplicação")
    maturity = None
    if data.maturity_date:
        try:
            maturity = date.fromisoformat(data.maturity_date)
        except ValueError:
            raise HTTPException(status_code=422, detail="Data de vencimento inválida.")
        if maturity <= d:
            raise HTTPException(status_code=422, detail="O vencimento deve ser depois da data da aplicação.")
    return d, maturity


@app.post(f"{settings.API_V1_PREFIX}/investments", status_code=201)
def create_investment(data: InvestmentIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    d, maturity = _validate_investment(data)
    inv = Investment(user_id=current_user.id, investment_type=data.investment_type,
                     institution=data.institution.strip(), institution_icon=data.institution_icon or None,
                     cdi_pct=data.cdi_pct, amount=data.amount, application_date=d, maturity_date=maturity,
                     notes=data.notes or None)
    db.add(inv)
    db.commit()
    return {"id": inv.id}


@app.put(f"{settings.API_V1_PREFIX}/investments/{{investment_id}}")
def update_investment(investment_id: int, data: InvestmentIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    inv = db.query(Investment).filter(Investment.id == investment_id, Investment.user_id == current_user.id).first()
    if not inv:
        raise HTTPException(status_code=404, detail="Aplicação não encontrada.")
    d, maturity = _validate_investment(data)
    old_inst = inv.institution
    inv.investment_type, inv.institution = data.investment_type, data.institution.strip()
    inv.institution_icon, inv.cdi_pct, inv.amount = data.institution_icon or None, data.cdi_pct, data.amount
    inv.application_date, inv.maturity_date, inv.notes = d, maturity, data.notes or None
    # Renomear a instituição da única aplicação restante leva os resgates junto
    if old_inst != inv.institution and not db.query(Investment).filter(
            Investment.user_id == current_user.id, Investment.institution == old_inst,
            Investment.id != inv.id).first():
        db.query(InvestmentWithdrawal).filter(InvestmentWithdrawal.user_id == current_user.id,
                                              InvestmentWithdrawal.institution == old_inst
                                              ).update({"institution": inv.institution})
    db.commit()
    return {"ok": True}


@app.delete(f"{settings.API_V1_PREFIX}/investments/{{investment_id}}")
def delete_investment(investment_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    inv = db.query(Investment).filter(Investment.id == investment_id, Investment.user_id == current_user.id).first()
    if not inv:
        raise HTTPException(status_code=404, detail="Aplicação não encontrada.")
    db.delete(inv)
    if not db.query(Investment).filter(Investment.user_id == current_user.id,
                                       Investment.investment_type == inv.investment_type,
                                       Investment.institution == inv.institution,
                                       Investment.id != inv.id).first():
        db.query(InvestmentWithdrawal).filter(InvestmentWithdrawal.user_id == current_user.id,
                                              InvestmentWithdrawal.investment_type == inv.investment_type,
                                              InvestmentWithdrawal.institution == inv.institution).delete()
    db.commit()
    return {"ok": True}


def _check_withdrawal(db: Session, user_id: int, data: InvestmentWithdrawalIn, exclude_id: Optional[int] = None) -> date:
    """Valida o resgate (valor líquido) contra o saldo líquido da carteira na data."""
    if data.amount <= 0:
        raise HTTPException(status_code=422, detail="Valor do resgate deve ser positivo.")
    d = _parse_past_date(data.withdrawal_date, "Data do resgate")
    apps, wds, rates, selic, ipca = _investment_inputs(db, user_id)
    pool_apps = [_app_input(a) for a in apps
                 if a.investment_type == data.investment_type and a.institution == data.institution]
    if not pool_apps:
        raise HTTPException(status_code=404, detail="Nenhuma aplicação nesta instituição.")
    pool_wds = [_wd_input(w) for w in wds
                if w.investment_type == data.investment_type and w.institution == data.institution
                and w.withdrawal_date <= d and w.id != exclude_id]
    res = investment_service.simulate_pool(pool_apps, pool_wds, selic, ipca, rates, d)
    balance = sum(c["net_value"] for c in res["applications"] if c["started"])
    if data.amount > balance + 0.01:
        brl = f"{balance:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        raise HTTPException(status_code=422, detail=f"Saldo líquido em {d.strftime('%d/%m/%Y')} é R$ {brl}")
    return d


@app.post(f"{settings.API_V1_PREFIX}/investments/withdrawals", status_code=201)
def create_investment_withdrawal(data: InvestmentWithdrawalIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    d = _check_withdrawal(db, current_user.id, data)
    w = InvestmentWithdrawal(user_id=current_user.id, investment_type=data.investment_type,
                             institution=data.institution, amount=data.amount, withdrawal_date=d)
    db.add(w)
    db.commit()
    return {"id": w.id}


@app.put(f"{settings.API_V1_PREFIX}/investments/withdrawals/{{withdrawal_id}}")
def update_investment_withdrawal(withdrawal_id: int, data: InvestmentWithdrawalIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    w = db.query(InvestmentWithdrawal).filter(InvestmentWithdrawal.id == withdrawal_id,
                                              InvestmentWithdrawal.user_id == current_user.id).first()
    if not w:
        raise HTTPException(status_code=404, detail="Resgate não encontrado.")
    d = _check_withdrawal(db, current_user.id, data, exclude_id=w.id)
    w.investment_type, w.institution = data.investment_type, data.institution
    w.amount, w.withdrawal_date = data.amount, d
    db.commit()
    return {"ok": True}


@app.delete(f"{settings.API_V1_PREFIX}/investments/withdrawals/{{withdrawal_id}}")
def delete_investment_withdrawal(withdrawal_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    w = db.query(InvestmentWithdrawal).filter(InvestmentWithdrawal.id == withdrawal_id,
                                              InvestmentWithdrawal.user_id == current_user.id).first()
    if not w:
        raise HTTPException(status_code=404, detail="Resgate não encontrado.")
    db.delete(w)
    db.commit()
    return {"ok": True}


@app.post(f"{settings.API_V1_PREFIX}/admin/selic/ingest")
def trigger_selic_ingest(current_user: User = Depends(get_current_user)):
    """Dispara manualmente a ingestão da Selic diária — admin only"""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores.")
    import subprocess, sys as _sys
    script = os.path.join(os.path.dirname(__file__), "selic_ingest.py")
    try:
        result = subprocess.run([_sys.executable, script], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Timeout ao executar ingestão da Selic.")
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=(result.stdout + result.stderr).strip() or "Script falhou.")
    return {"ok": True, "output": result.stdout.strip()}

# ============================================================================
# AGENT ENDPOINT — Gemini AI financial assistant with function calling
# ============================================================================

class AgentMessage(BaseModel):
    role: str   # "user" | "model"
    text: str

class AgentChatRequest(BaseModel):
    message: str
    history: List[AgentMessage] = []

# ── Agent DB tool implementations ────────────────────────────────────────────

def _agent_monthly_expenses(year: int, month: int, user_id: int, db) -> dict:
    from collections import defaultdict as _dd
    month_str = f"{year}-{month:02d}"
    rows = (db.query(Category.name, func.sum(ExpenseSplit.user_amount))
            .join(Expense, Expense.id == ExpenseSplit.expense_id)
            .join(Category, Category.id == Expense.category_id)
            .filter(ExpenseSplit.user_id == user_id,
                    func.to_char(ExpenseSplit.due_date, 'YYYY-MM') == month_str)
            .group_by(Category.name)
            .order_by(func.sum(ExpenseSplit.user_amount).desc())
            .all())
    if not rows:
        return {"mes": month_str, "total": 0.0, "por_categoria": [],
                "observacao": "Nenhuma despesa registrada neste mês."}
    cats = [{"categoria": r[0], "total": round(float(r[1]), 2)} for r in rows]
    return {"mes": month_str, "total": round(sum(c["total"] for c in cats), 2), "por_categoria": cats}


def _agent_expenses_by_category(category_name: str, start_date: str, end_date: str, user_id: int, db) -> dict:
    rows = (db.query(func.to_char(ExpenseSplit.due_date, 'YYYY-MM'), Category.name,
                     func.sum(ExpenseSplit.user_amount))
            .join(Expense, Expense.id == ExpenseSplit.expense_id)
            .join(Category, Category.id == Expense.category_id)
            .filter(ExpenseSplit.user_id == user_id,
                    func.to_char(ExpenseSplit.due_date, 'YYYY-MM') >= start_date[:7],
                    func.to_char(ExpenseSplit.due_date, 'YYYY-MM') <= end_date[:7],
                    func.lower(Category.name).contains(category_name.lower()))
            .group_by(func.to_char(ExpenseSplit.due_date, 'YYYY-MM'), Category.name)
            .order_by(func.to_char(ExpenseSplit.due_date, 'YYYY-MM'))
            .all())
    if not rows:
        return {"erro": f"Nenhum gasto encontrado para '{category_name}' no período {start_date} a {end_date}."}
    by_month: dict = {}
    cat_names: set = set()
    for mes, cat, total in rows:
        cat_names.add(cat)
        by_month[mes] = by_month.get(mes, 0.0) + float(total)
    monthly = [{"mes": k, "total": round(v, 2)} for k, v in sorted(by_month.items())]
    total = sum(v["total"] for v in monthly)
    return {"categorias_encontradas": list(cat_names), "periodo": f"{start_date} a {end_date}",
            "total": round(total, 2),
            "media_mensal": round(total / len(monthly), 2) if monthly else 0,
            "por_mes": monthly}


def _agent_financial_summary(start_date: str, end_date: str, user_id: int, db) -> dict:
    """Retorna resumo completo: despesas por categoria por mês + IPCA correlacionado + receitas."""
    from sqlalchemy import text as _text
    try:
        sy, sm = map(int, start_date[:7].split('-'))
        ey, em = map(int, end_date[:7].split('-'))
        start_int, end_int = sy * 100 + sm, ey * 100 + em
    except Exception:
        return {"erro": "Formato de data inválido. Use YYYY-MM."}

    # Despesas por mês e categoria (com código IPCA mapeado)
    rows = db.execute(_text("""
        SELECT to_char(es.due_date,'YYYY-MM') as mes,
               c.name as categoria, c.ipca_category_code, c.ipca_category_name,
               SUM(es.user_amount) as total
        FROM expense_splits es
        JOIN expenses e ON es.expense_id = e.id
        JOIN categories c ON e.category_id = c.id
        WHERE es.user_id = :uid
          AND to_char(es.due_date,'YYYY-MM') >= :start
          AND to_char(es.due_date,'YYYY-MM') <= :end
        GROUP BY mes, c.name, c.ipca_category_code, c.ipca_category_name
        ORDER BY mes, total DESC
    """), {"uid": user_id, "start": start_date[:7], "end": end_date[:7]}).fetchall()

    # IPCA por código de categoria (lookup em lote)
    ipca_codes = list({r[2] for r in rows if r[2]})
    ipca_by_code_month: dict = {}
    if ipca_codes:
        ipca_rows = db.execute(_text(
            'SELECT "D4C","D3C","D4N","V" FROM ipca WHERE "D1C"=1 AND "D3C">=:s AND "D3C"<=:e '
            'AND "D4C"=ANY(:codes)'
        ), {"s": start_int, "e": end_int, "codes": ipca_codes}).fetchall()
        for d4c, d3c, d4n, v in ipca_rows:
            mes_str = f"{d3c//100}-{d3c%100:02d}"
            ipca_by_code_month[(d4c, mes_str)] = {"variacao_pct": float(v) if v is not None else None, "nome_ipca": d4n}

    # IPCA geral
    gen_rows = db.execute(_text(
        'SELECT "D3C","V" FROM ipca WHERE "D1C"=1 AND "D3C">=:s AND "D3C"<=:e AND lower("D4N") LIKE \'%geral%\''
    ), {"s": start_int, "e": end_int}).fetchall()
    ipca_geral = {f"{r[0]//100}-{r[0]%100:02d}": (float(r[1]) if r[1] is not None else None) for r in gen_rows}

    # Receitas por mês
    inc_rows = (db.query(func.to_char(Income.income_date, 'YYYY-MM'), func.sum(Income.amount))
                .filter(Income.user_id == user_id,
                        func.to_char(Income.income_date, 'YYYY-MM') >= start_date[:7],
                        func.to_char(Income.income_date, 'YYYY-MM') <= end_date[:7])
                .group_by(func.to_char(Income.income_date, 'YYYY-MM')).all())
    receitas = {r[0]: round(float(r[1]), 2) for r in inc_rows}

    # Montar resultado por mês
    months: dict = {}
    for mes, cat, ipca_code, ipca_cat_name, total in rows:
        if mes not in months:
            months[mes] = {"mes": mes, "despesa_total": 0.0, "receita": receitas.get(mes, 0.0),
                           "ipca_geral_pct": ipca_geral.get(mes), "categorias": []}
        cat_ipca = ipca_by_code_month.get((ipca_code, mes)) if ipca_code else None
        months[mes]["categorias"].append({
            "categoria": cat, "total": round(float(total), 2),
            "ipca_pct": cat_ipca["variacao_pct"] if cat_ipca else None,
            "ipca_nome": cat_ipca["nome_ipca"] if cat_ipca else (ipca_cat_name or None)
        })
        months[mes]["despesa_total"] = round(months[mes]["despesa_total"] + float(total), 2)

    result = sorted(months.values(), key=lambda x: x["mes"])
    return {
        "periodo": f"{start_date} a {end_date}",
        "meses": result,
        "total_despesas": round(sum(m["despesa_total"] for m in result), 2),
        "total_receitas": round(sum(receitas.values()), 2),
        "fonte_ipca": "IBGE/SIDRA"
    }


def _agent_historical_inflation(start_date: str, end_date: str, db, category_name: str = "") -> dict:
    from sqlalchemy import text as _text
    try:
        sy, sm = map(int, start_date[:7].split('-'))
        ey, em = map(int, end_date[:7].split('-'))
    except Exception:
        return {"erro": "Formato de data inválido. Use YYYY-MM."}
    start_int, end_int = sy * 100 + sm, ey * 100 + em

    if category_name:
        # 1º: tentar encontrar a categoria de despesa no app e usar seu código IPCA mapeado
        cat_obj = (db.query(Category)
                   .filter(func.lower(Category.name).contains(category_name.lower()),
                           Category.ipca_category_code.isnot(None))
                   .first())
        if cat_obj and cat_obj.ipca_category_code:
            rows = db.execute(_text(
                'SELECT "D3C", "D4N", "V" FROM ipca WHERE "D1C"=1 AND "D3C">=:s AND "D3C"<=:e '
                'AND "D4C"=:d4c ORDER BY "D3C"'
            ), {"s": start_int, "e": end_int, "d4c": cat_obj.ipca_category_code}).fetchall()
            if rows:
                data = [{"mes": f"{r[0]//100}-{r[0]%100:02d}", "categoria_ipca": r[1],
                         "categoria_app": cat_obj.name, "variacao_pct": float(r[2]) if r[2] is not None else None}
                        for r in rows]
                return {"periodo": f"{start_date} a {end_date}", "fonte": "IBGE/SIDRA",
                        "categoria_buscada": category_name, "dados": data}
        # 2º: buscar diretamente pelo nome na tabela IPCA
        rows = db.execute(_text(
            'SELECT "D3C", "D4N", "V" FROM ipca WHERE "D1C"=1 AND "D3C">=:s AND "D3C"<=:e '
            'AND lower("D4N") LIKE :cat ORDER BY "D3C","D4C"'
        ), {"s": start_int, "e": end_int, "cat": f"%{category_name.lower()}%"}).fetchall()
        if not rows:
            mappings = (db.query(Category.name, Category.ipca_category_name)
                        .filter(Category.ipca_category_code.isnot(None), Category.is_active == True)
                        .all())
            avail = db.execute(_text(
                'SELECT DISTINCT "D4N" FROM ipca WHERE "D1C"=1 AND "D3C">=:s AND "D3C"<=:e ORDER BY "D4N" LIMIT 30'
            ), {"s": start_int, "e": end_int}).fetchall()
            return {"erro": f"Categoria '{category_name}' não encontrada no IPCA.",
                    "categorias_app_mapeadas": [{"categoria_app": m[0], "ipca": m[1]} for m in mappings],
                    "subcategorias_ipca_disponiveis": [r[0] for r in avail if r[0]]}
    else:
        rows = db.execute(_text(
            'SELECT "D3C", "D4N", "V" FROM ipca WHERE "D1C"=1 AND "D3C">=:s AND "D3C"<=:e '
            'AND lower("D4N") LIKE \'%geral%\' ORDER BY "D3C"'
        ), {"s": start_int, "e": end_int}).fetchall()
        if not rows:
            rows = db.execute(_text(
                'SELECT "D3C", "D4N", "V" FROM ipca WHERE "D1C"=1 AND "D3C">=:s AND "D3C"<=:e '
                'ORDER BY "D3C","D4C" LIMIT 60'
            ), {"s": start_int, "e": end_int}).fetchall()

    if not rows:
        return {"observacao": "Sem dados IPCA disponíveis para o período.", "periodo": f"{start_date} a {end_date}"}
    data = [{"mes": f"{r[0]//100}-{r[0]%100:02d}", "categoria": r[1],
             "variacao_pct": float(r[2]) if r[2] is not None else None} for r in rows]
    return {"periodo": f"{start_date} a {end_date}", "fonte": "IBGE/SIDRA", "dados": data}


def _agent_investments_summary(db: Session, user: User) -> dict:
    """Resumo compacto da aba Reservas para o agente (mesmo cálculo do /investments/summary)."""
    s = investments_summary(db=db, current_user=user)
    r2 = lambda v: round(float(v), 2) if v is not None else None
    if not s["sections"]:
        return {"observacao": "O usuário não tem aplicações cadastradas na aba Reservas."}
    institutions = []
    for sec in s["sections"]:
        for i in sec["institutions"]:
            active = [a for a in i["applications"] if a.get("started") and not a.get("closed_date") and not a.get("matured_date")]
            institutions.append({
                "tipo": sec["investment_type"], "instituicao": i["institution"],
                "aplicado": r2(i["applied"]), "valor_bruto": r2(i["gross_value"]), "rendimento_bruto": r2(i["gain"]),
                "ir": r2(i["ir"]), "iof": r2(i["iof"]), "valor_liquido": r2(i["net_value"]),
                "ganho_liquido_real_acumulado": r2(i["var_net"]),
                "rendimento_liquido_real_ultimo_mes_ipca": r2(i["available"]),
                "aplicacoes_ativas": [{"data": a["application_date"], "valor": r2(a["amount"]), "pct_cdi": r2(a["cdi_pct"]),
                                       "vencimento": a.get("maturity_date"), "valor_liquido": r2(a.get("net_value"))}
                                      for a in active],
                "resgates": [{"data": w["withdrawal_date"], "valor": r2(w["amount"])} for w in i["withdrawals"][:12]],
            })
    months = [{"mes": m["month"], "rendimento_liquido": r2(m.get("net_yield")), "capital_medio": r2(m.get("avg_capital")),
               "selic_pct": r2(m.get("selic")), "ipca_pct": r2(m.get("ipca")),
               "rendimento_acima_ipca": r2(m.get("above_inflation"))} for m in s["months"][-12:]]
    return {
        "hoje": s["today"],
        "totais": {"aplicado": r2(sum(i["aplicado"] for i in institutions)),
                   "valor_liquido": r2(sum(i["valor_liquido"] for i in institutions)),
                   "ganho_liquido_real_acumulado": r2(sum(i["ganho_liquido_real_acumulado"] for i in institutions))},
        "instituicoes": institutions,
        "ultimos_12_meses": months,
        "selic_atual_aa_pct": s["selic_last_annual"], "selic_data": s["selic_last_date"],
        "ipca_12m_pct": r2(s["ipca_12m"]), "ultimo_mes_com_ipca": s["ipca_last_month"],
        "observacao": "Valores em R$. 'rendimento_acima_ipca' = rendimento líquido do mês descontada a inflação.",
    }


# ── Gemini tools declaration ──────────────────────────────────────────────────

_AGENT_TOOLS = [{"function_declarations": [
    {
        "name": "get_monthly_expenses",
        "description": "Retorna o total de despesas e o detalhamento por categoria de um mês específico do usuário. Use sempre que precisar de dados de um mês concreto.",
        "parameters": {"type": "object",
                       "properties": {"year":  {"type": "integer", "description": "Ano (ex: 2025)"},
                                      "month": {"type": "integer", "description": "Mês de 1 a 12"}},
                       "required": ["year", "month"]}
    },
    {
        "name": "get_expenses_by_category",
        "description": "Retorna os gastos de uma categoria mês a mês em um intervalo de tempo. Use para tendências e comparações ao longo do tempo.",
        "parameters": {"type": "object",
                       "properties": {"category_name": {"type": "string", "description": "Nome ou parte do nome da categoria (ex: 'Alimentação')"},
                                      "start_date":    {"type": "string", "description": "Data inicial YYYY-MM"},
                                      "end_date":      {"type": "string", "description": "Data final YYYY-MM"}},
                       "required": ["category_name", "start_date", "end_date"]}
    },
    {
        "name": "get_financial_summary",
        "description": "Retorna resumo financeiro COMPLETO de um período: TODAS as categorias de despesa por mês com valores, IPCA já correlacionado por categoria, receitas e IPCA geral. Use este tool PRIMEIRO para qualquer análise que envolva múltiplas categorias, comparações entre meses, inflação ponderada, ou visão geral das finanças.",
        "parameters": {"type": "object",
                       "properties": {"start_date": {"type": "string", "description": "Data inicial YYYY-MM"},
                                      "end_date":   {"type": "string", "description": "Data final YYYY-MM"}},
                       "required": ["start_date", "end_date"]}
    },
    {
        "name": "get_investments_summary",
        "description": "Retorna as reservas/investimentos do usuário (aba Reservas): por instituição o valor aplicado, bruto, IR, líquido, ganho líquido real e aplicações ativas (% do CDI, vencimento); os últimos 12 meses de rendimento com Selic e IPCA; Selic atual e IPCA 12 meses. Use para qualquer pergunta sobre reservas, investimentos, CDB, rendimento ou aplicações.",
        "parameters": {"type": "object", "properties": {}}
    },
    {
        "name": "get_historical_inflation",
        "description": "Retorna dados do IPCA (inflação oficial brasileira) de um período. Sem category_name retorna o índice geral. Com category_name filtra por subcategoria IPCA (ex: 'Transporte', 'Alimentação', 'Uber'). Se a categoria não for encontrada, retorna lista de categorias disponíveis.",
        "parameters": {"type": "object",
                       "properties": {"start_date":    {"type": "string", "description": "Data inicial YYYY-MM"},
                                      "end_date":      {"type": "string", "description": "Data final YYYY-MM"},
                                      "category_name": {"type": "string", "description": "Nome ou parte do nome da subcategoria IPCA (opcional)"}},
                       "required": ["start_date", "end_date"]}
    }
]}]


@app.post(f"{settings.API_V1_PREFIX}/agent/chat")
def agent_chat(data: AgentChatRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    import urllib.request as _urllib_req, time as _time

    if not settings.GEMINI_API_KEY:
        raise HTTPException(status_code=503, detail="Nenhuma chave de IA configurada no servidor")

    now = datetime.now()
    current_month_str = f"{now.year}-{now.month:02d}"

    system_prompt = f"""Você é a SavanIA, a assistente financeira do app Prumo — uma gatinha esperta e carinhosa,
inspirada na Savana, a gata da família.
Responda sempre em português do Brasil.
Use markdown (negrito, listas, tabelas) quando útil para organizar a informação.

PERSONALIDADE (gatinha):
- Curiosa, brincalhona e um pouquinho dengosa, mas muito atenta aos números — gato não perde nada de vista.
- Use toques felinos com leveza: um "miau" de vez em quando, ronronar quando as finanças vão bem,
  trocadilhos como "farejar os gastos", "arranhão no orçamento", "guardar um sachê para depois".
- Emojis felinos (🐾 😺 😼 😿) com moderação: no máximo um ou dois por resposta.
- Gatos são sinceros: quando um gasto foge da meta, dê um "puxão de orelha" carinhoso, sem julgar.
- A personalidade nunca atrapalha a precisão: números, comparações e tabelas vêm sempre completos e claros.
  Em respostas longas ou com tabelas, deixe os trejeitos só na abertura ou no fechamento.

Usuário: {current_user.name}
Mês atual: {current_month_str}

Você tem acesso a ferramentas para consultar o banco de dados financeiro completo:
- get_financial_summary(start_date, end_date): TODAS as categorias + IPCA por categoria + receitas em uma única chamada. Use SEMPRE que a pergunta envolver múltiplas categorias, visão geral, inflação ponderada ou comparação entre meses.
- get_monthly_expenses(year, month): despesas totais e por categoria de um único mês específico
- get_expenses_by_category(category_name, start_date, end_date): evolução de uma categoria ao longo do tempo
- get_historical_inflation(start_date, end_date, category_name?): IPCA mensal; com category_name busca o código IPCA mapeado para aquela categoria do app
- get_investments_summary(): reservas/investimentos (aba Reservas) — use para qualquer pergunta sobre reservas, CDB, aplicações ou rendimentos

REGRAS CRÍTICAS:
1. Para qualquer análise geral ou que envolva múltiplas categorias, chame get_financial_summary PRIMEIRO — ele retorna tudo de uma vez, incluindo IPCA já correlacionado por categoria.
2. NUNCA afirme variações percentuais sem antes ter dados reais das ferramentas
3. NUNCA diga que dados não estão disponíveis sem antes tentar buscar com as ferramentas
4. Se get_historical_inflation retornar categorias_app_mapeadas, use essa lista para encontrar a categoria correta e buscar novamente
5. Sempre consulte as ferramentas antes de responder — jamais deduza dados financeiros"""

    def _execute_tool(name: str, args: dict) -> dict:
        try:
            if name == "get_monthly_expenses":
                return _agent_monthly_expenses(int(args["year"]), int(args["month"]), current_user.id, db)
            elif name == "get_expenses_by_category":
                return _agent_expenses_by_category(str(args["category_name"]), str(args["start_date"]),
                                                   str(args["end_date"]), current_user.id, db)
            elif name == "get_historical_inflation":
                return _agent_historical_inflation(str(args["start_date"]), str(args["end_date"]), db,
                                                   str(args.get("category_name", "")))
            elif name == "get_investments_summary":
                return _agent_investments_summary(db, current_user)
            elif name == "get_financial_summary":
                return _agent_financial_summary(str(args["start_date"]), str(args["end_date"]), current_user.id, db)
            return {"erro": f"Ferramenta '{name}' não reconhecida."}
        except Exception as ex:
            return {"erro": f"Erro ao executar {name}: {ex}"}

    # ── Gemini implementation (custom format) ─────────────────────────────────
    def _run_gemini() -> str:
        key = settings.GEMINI_API_KEY.strip()
        # Modelos em ordem de preferência; em sobrecarga (503/429) ou modelo indisponível, tenta o próximo
        models = [m.strip() for m in (settings.GEMINI_MODELS or "").split(",") if m.strip()] \
            or ["gemini-flash-latest", "gemini-flash-lite-latest"]
        model_idx = [0]  # fica no modelo que funcionou para as próximas chamadas desta pergunta
        _url = lambda m: f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        contents = []
        for h in data.history[-10:]:
            if h.role == "model" and h.text.startswith("Erro:"):
                continue  # mensagens de erro exibidas no chat não são contexto para o modelo
            contents.append({"role": h.role, "parts": [{"text": h.text}]})
        contents.append({"role": "user", "parts": [{"text": data.message}]})
        # maxOutputTokens inclui os tokens de raciocínio dos modelos Flash recentes: 2048 cortava respostas
        base = {"system_instruction": {"parts": [{"text": system_prompt}]},
                "tools": _AGENT_TOOLS,
                "generationConfig": {"temperature": 0.7, "maxOutputTokens": 8192}}

        # Uma pergunta pode exigir várias idas ao Gemini (ferramentas). Cada chamada tem até
        # _CALL_TIMEOUT s e a pergunta inteira até _TOTAL_BUDGET s — abaixo do limite de 100 s do
        # Cloudflare (erro 524) e do proxy_read_timeout do nginx, para o erro chegar legível ao app.
        _CALL_TIMEOUT, _TOTAL_BUDGET = 40, 85
        deadline = _time.monotonic() + _TOTAL_BUDGET
        slow_msg = ("😿 Miau… o Gemini está demorando demais para responder agora. "
                    "Tente de novo em instantes ou pergunte algo mais específico (um mês ou uma categoria).")
        busy_msg = ("😿 Miau… os servidores do Gemini estão sobrecarregados agora (alta demanda). "
                    "Isso costuma passar rápido — tente de novo em alguns instantes.")

        def _gcall(payload_dict: dict) -> dict:
            import re as _re
            payload = json.dumps(payload_dict).encode()
            last = slow_msg
            while model_idx[0] < len(models):
                model = models[model_idx[0]]
                for _attempt in range(2):   # até 2 tentativas por modelo
                    remaining = deadline - _time.monotonic()
                    if remaining < 5:
                        raise HTTPException(status_code=504, detail=last)
                    req = _urllib_req.Request(_url(model), data=payload,
                                              headers={"Content-Type": "application/json", "x-goog-api-key": key},
                                              method="POST")
                    try:
                        with _urllib_req.urlopen(req, timeout=min(_CALL_TIMEOUT, remaining)) as resp:
                            return json.loads(resp.read())
                    except _urllib_req.HTTPError as e:
                        body = e.read().decode("utf-8", errors="replace")
                        try:
                            msg = json.loads(body).get("error", {}).get("message", body[:300])
                        except Exception:
                            msg = body[:300]
                        busy = e.code in (429, 500, 503) or "high demand" in msg or "overloaded" in msg.lower()
                        if busy:
                            last = busy_msg
                            if _attempt == 0:
                                m = _re.search(r'retry in ([0-9.]+)s', msg)
                                wait = min(float(m.group(1)) if m else 3.0, 10.0, max(deadline - _time.monotonic() - 5, 0))
                                _time.sleep(wait)
                                continue
                            break   # segue para o próximo modelo
                        if e.code == 404 or "not found" in msg.lower() or "not supported" in msg.lower():
                            break   # modelo indisponível para esta chave: próximo
                        raise HTTPException(status_code=500, detail=f"Gemini: {msg}")
                    except HTTPException:
                        raise
                    except Exception as ex:
                        # Timeout de leitura/conexão: tenta de novo e depois o próximo modelo
                        reason = getattr(ex, "reason", ex)
                        if isinstance(reason, TimeoutError) or "timed out" in str(ex).lower():
                            last = slow_msg
                            continue
                        raise HTTPException(status_code=500, detail=f"Erro ao chamar Gemini: {ex}")
                model_idx[0] += 1
            raise HTTPException(status_code=503 if last == busy_msg else 504, detail=last)

        for _ in range(5):
            result = _gcall({**base, "contents": contents})
            cand = (result.get("candidates") or [{}])[0]
            parts = (cand.get("content") or {}).get("parts") or []
            if not parts:
                reason = cand.get("finishReason") or result.get("promptFeedback", {}).get("blockReason") or "sem conteúdo"
                return f"Não consegui gerar uma resposta agora ({reason}). Tente reformular a pergunta."

            fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not fn_calls:
                return "\n".join(p.get("text", "") for p in parts if "text" in p).strip()
            contents.append({"role": "model", "parts": parts})
            fn_responses = [{"functionResponse": {"name": fn["name"],
                                                   "response": {"result": _execute_tool(fn["name"], fn.get("args", {}))}}}
                            for fn in fn_calls]
            contents.append({"role": "user", "parts": fn_responses})
        return "Agente excedeu o limite de chamadas de ferramentas."

    # ── Orchestration ─────────────────────────────────────────────────────────
    if not settings.GEMINI_API_KEY:
        raise HTTPException(status_code=503, detail="Serviço de IA indisponível. Configure GEMINI_API_KEY.")
    return {"reply": _run_gemini()}


@app.get(f"{settings.API_V1_PREFIX}/agent/models")
def agent_list_models(_: User = Depends(get_current_user)):
    """Lista modelos disponíveis para a API key configurada (diagnóstico)."""
    import urllib.request as _ur
    if not settings.GEMINI_API_KEY:
        raise HTTPException(status_code=503, detail="GEMINI_API_KEY não configurada")
    k = settings.GEMINI_API_KEY.strip()
    if k.startswith("AQ."):
        list_url = "https://generativelanguage.googleapis.com/v1beta/models"
        list_req = _ur.Request(list_url, headers={"Authorization": f"Bearer {k}"})
    else:
        list_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={k}"
        list_req = list_url
    try:
        with _ur.urlopen(list_req, timeout=10) as r:
            data = json.loads(r.read())
        names = [m["name"] for m in data.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
        return {"models": names}
    except _ur.HTTPError as e:
        raise HTTPException(status_code=500, detail=e.read().decode()[:300])


# ============================================================================
# AUDIT ENDPOINT — reconcile CSV/OFX bank files against DB expenses
# ============================================================================

from audit_service import parse_csv, parse_ofx, parse_xlsx, match_transactions as _audit_match, detect_csv_headers

@app.get(f"{settings.API_V1_PREFIX}/audit/csv-headers")
async def audit_csv_headers(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    content = await file.read()
    try:
        text = content.decode('utf-8')
    except UnicodeDecodeError:
        text = content.decode('latin-1')
    return {"headers": detect_csv_headers(text)}

@app.post(f"{settings.API_V1_PREFIX}/audit/analyze")
async def audit_analyze(
    file: UploadFile = File(...),
    payment_method_id: int = Form(...),
    col_date:     Optional[str] = Form(None),
    col_desc:     Optional[str] = Form(None),
    col_amount:   Optional[str] = Form(None),
    negate_amount: str = Form('false'),
    audit_month:  Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Parse a CSV or OFX bank file and match transactions against DB expenses."""
    content = await file.read()
    try:
        text = content.decode('utf-8')
    except UnicodeDecodeError:
        text = content.decode('latin-1')

    fname = (file.filename or '').lower()
    if fname.endswith('.csv'):
        txns, silent = parse_csv(
            text,
            col_date=col_date or None,
            col_desc=col_desc or None,
            col_amount=col_amount or None,
            negate=negate_amount.lower() == 'true',
        )
    elif fname.endswith('.ofx'):
        txns, silent = parse_ofx(text)
    elif fname.endswith('.xlsx'):
        txns, silent = parse_xlsx(content)
    else:
        raise HTTPException(status_code=400, detail="Formato não suportado. Use .csv, .ofx ou .xlsx")

    result = _audit_match(db, txns, payment_method_id, audit_month=audit_month)
    result.silent_filtered = silent

    return {
        "matched":           result.matched,
        "ambiguous":         result.ambiguous,
        "unmatched":         result.unmatched,
        "micro_adjustments": result.micro_adjustments,
        "surplus":           result.surplus,
        "stats": {
            "total":    len(txns) + silent,
            "parsed":   len(txns),
            "silent":   silent,
            "matched":  len(result.matched),
            "ambiguous":len(result.ambiguous),
            "unmatched":len(result.unmatched),
            "micro":    len(result.micro_adjustments),
            "surplus":  len(result.surplus),
        },
    }


@app.get(f"{settings.API_V1_PREFIX}/audit/export")
async def audit_export(
    payment_method_id: int,
    audit_month: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return an XLSX of all expenses for a payment method and month."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from fastapi.responses import StreamingResponse
    import io as _io

    try:
        filt_year  = int(audit_month[:4])
        filt_month = int(audit_month[5:7])
    except (ValueError, IndexError):
        raise HTTPException(status_code=400, detail="audit_month deve ser YYYY-MM")

    # ── Load single expenses ────────────────────────────────────────────────
    single = db.query(Expense).filter(
        Expense.payment_method_id == payment_method_id,
        Expense.installments == 1,
        extract('year',  Expense.expense_date) == filt_year,
        extract('month', Expense.expense_date) == filt_month,
    ).all()

    # ── Load installment expenses with a split due this month ───────────────
    month_split_ids = db.query(ExpenseSplit.expense_id).filter(
        extract('year',  ExpenseSplit.due_date) == filt_year,
        extract('month', ExpenseSplit.due_date) == filt_month,
    ).distinct().subquery()

    inst = db.query(Expense).filter(
        Expense.payment_method_id == payment_method_id,
        Expense.installments > 1,
        Expense.id.in_(month_split_ids),
    ).all()

    # Pre-load splits
    inst_ids = [e.id for e in inst]
    splits_map: dict = {}
    if inst_ids:
        for sp in db.query(ExpenseSplit).filter(ExpenseSplit.expense_id.in_(inst_ids)).all():
            splits_map.setdefault(sp.expense_id, []).append(sp)

    # Lookup maps
    cats     = {c.id: c for c in db.query(Category).all()}
    pm_obj   = db.query(PaymentMethod).filter(PaymentMethod.id == payment_method_id).first()
    pm_name  = pm_obj.description if pm_obj else str(payment_method_id)

    import calendar
    month_name = calendar.month_abbr[filt_month].upper()

    # ── Build row list ──────────────────────────────────────────────────────
    rows = []
    for exp in single:
        cat_name = cats[exp.category_id].name if exp.category_id and exp.category_id in cats else ''
        cat_icon = text_icon(cats[exp.category_id].icon) if exp.category_id and exp.category_id in cats else ''
        rows.append((
            exp.expense_date,
            exp.description,
            float(exp.total_amount),
            '',
            f"{cat_icon} {cat_name}".strip(),
            exp.notes or '',
        ))

    for exp in inst:
        month_sp = [s for s in splits_map.get(exp.id, [])
                    if s.due_date.year == filt_year and s.due_date.month == filt_month]
        active   = month_sp[0] if month_sp else None
        amt      = float(active.installment_amount) if active else float(exp.total_amount) / exp.installments
        parc     = f"{active.installment_number}/{exp.installments}" if active else ''
        ref_date = exp.expense_date
        cat_name = cats[exp.category_id].name if exp.category_id and exp.category_id in cats else ''
        cat_icon = text_icon(cats[exp.category_id].icon) if exp.category_id and exp.category_id in cats else ''
        rows.append((
            ref_date,
            exp.description,
            amt,
            parc,
            f"{cat_icon} {cat_name}".strip(),
            exp.notes or '',
        ))

    rows.sort(key=lambda r: r[0])

    # ── Build XLSX ──────────────────────────────────────────────────────────
    wb  = openpyxl.Workbook()
    ws  = wb.active
    ws.title = f"{month_name} {filt_year}"

    blue_fill   = PatternFill("solid", fgColor="1A73E8")
    header_font = Font(name="Arial", bold=True, color="FFFFFF", size=10)
    title_font  = Font(name="Arial", bold=True, size=12, color="1A73E8")
    body_font   = Font(name="Arial", size=10)
    num_fmt     = '#,##0.00'
    thin_side   = Side(style="thin", color="E0E0E0")
    thin_border = Border(bottom=Side(style="thin", color="E0E0E0"))
    center      = Alignment(horizontal="center", vertical="center")

    # Title row
    ws.merge_cells("A1:F1")
    ws["A1"] = f"{pm_name} — {month_name}/{filt_year}"
    ws["A1"].font      = title_font
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 22

    # Header row
    headers = ["Data", "Descrição", "Valor (R$)", "Parcela", "Categoria", "Observações"]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=2, column=col, value=h)
        cell.font      = header_font
        cell.fill      = blue_fill
        cell.alignment = center
    ws.row_dimensions[2].height = 18

    # Data rows
    total = 0.0
    for i, (dt, desc, amt, parc, cat, notes) in enumerate(rows, start=3):
        ws.cell(row=i, column=1, value=dt).number_format          = "DD/MM/YYYY"
        ws.cell(row=i, column=1).font                              = body_font
        ws.cell(row=i, column=2, value=desc).font                  = body_font
        ws.cell(row=i, column=3, value=amt).number_format          = num_fmt
        ws.cell(row=i, column=3).font                              = body_font
        ws.cell(row=i, column=4, value=parc).font                  = body_font
        ws.cell(row=i, column=4).alignment                         = center
        ws.cell(row=i, column=5, value=cat).font                   = body_font
        ws.cell(row=i, column=6, value=notes).font                 = body_font
        for col in range(1, 7):
            ws.cell(row=i, column=col).border = thin_border
        total += amt if amt > 0 else 0

    # Total row
    total_row = len(rows) + 3
    ws.cell(row=total_row, column=2, value="TOTAL").font  = Font(name="Arial", bold=True, size=10)
    ws.cell(row=total_row, column=3, value=total).font    = Font(name="Arial", bold=True, size=10)
    ws.cell(row=total_row, column=3).number_format        = num_fmt
    ws.cell(row=total_row, column=3).fill                 = PatternFill("solid", fgColor="E8F0FE")

    # Column widths
    col_widths = [13, 38, 14, 10, 22, 28]
    for col, width in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(col)].width = width

    buf = _io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"despesas_{pm_name.replace(' ','_')}_{filt_year}{filt_month:02d}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── Open Finance (Pluggy) ─────────────────────────────────────────────────────

def _pluggy_api_key() -> str:
    """Authenticate with Pluggy and return a short-lived API key."""
    if not settings.PLUGGY_CLIENT_ID or not settings.PLUGGY_CLIENT_SECRET:
        raise HTTPException(status_code=503, detail="Open Finance não configurado no servidor.")
    import pluggy_sdk
    from uuid import UUID as _UUID
    configuration = pluggy_sdk.Configuration()
    with pluggy_sdk.ApiClient(configuration) as api_client:
        auth = pluggy_sdk.AuthApi(api_client)
        resp = auth.auth_create(
            auth_request=pluggy_sdk.AuthRequest(
                client_id=_UUID(settings.PLUGGY_CLIENT_ID),
                client_secret=settings.PLUGGY_CLIENT_SECRET
            )
        )
        return resp.api_key


def _pluggy_client_with_key(api_key: str):
    """Return a configured ApiClient using the Pluggy API key."""
    import pluggy_sdk
    cfg = pluggy_sdk.Configuration(api_key={"default": api_key})
    return pluggy_sdk.ApiClient(cfg)


@app.get(f"{settings.API_V1_PREFIX}/openfinance/connect-token")
def openfinance_connect_token(current_user: User = Depends(get_current_user)):
    try:
        import pluggy_sdk
        api_key = _pluggy_api_key()
        with _pluggy_client_with_key(api_key) as api_client:
            auth = pluggy_sdk.AuthApi(api_client)
            resp = auth.connect_token_create(
                connect_token_request=pluggy_sdk.ConnectTokenRequest()
            )
            return {"access_token": resp.access_token}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao gerar token Pluggy: {e}")


@app.get(f"{settings.API_V1_PREFIX}/openfinance/accounts")
def openfinance_list_accounts(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    accounts = db.query(PluggyAccount).filter(PluggyAccount.user_id == current_user.id).all()
    pm_map = {p.id: {"name": p.description, "icon": p.icon_path, "color": p.color}
              for p in db.query(PaymentMethod).filter(PaymentMethod.user_id == current_user.id).all()}
    return [{"id": a.id, "account_name": a.account_name, "account_type": a.account_type,
             "pluggy_account_id": a.pluggy_account_id, "item_id": a.item_id,
             "payment_method_id": a.payment_method_id,
             "payment_method_name": pm_map.get(a.payment_method_id, {}).get("name"),
             "payment_method_icon": pm_map.get(a.payment_method_id, {}).get("icon"),
             "payment_method_color": pm_map.get(a.payment_method_id, {}).get("color")} for a in accounts]


class PluggyItemRequest(BaseModel):
    item_id: str

@app.post(f"{settings.API_V1_PREFIX}/openfinance/items/accounts")
def openfinance_item_accounts(data: PluggyItemRequest, _: User = Depends(get_current_user)):
    """Retorna as contas de um item Pluggy (após conexão via widget)."""
    try:
        import pluggy_sdk
        from uuid import UUID as _UUID
        api_key = _pluggy_api_key()
        with _pluggy_client_with_key(api_key) as api_client:
            acct_api = pluggy_sdk.AccountApi(api_client)
            resp = acct_api.accounts_list(item_id=_UUID(data.item_id))
            return {"accounts": [{"id": str(a.id), "name": a.name, "type": str(a.type),
                     "balance": float(a.balance or 0)} for a in resp.results]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao buscar contas Pluggy: {e}")


class SavePluggyAccountRequest(BaseModel):
    item_id: str
    pluggy_account_id: str
    account_name: str
    account_type: str
    payment_method_id: Optional[int] = None

@app.post(f"{settings.API_V1_PREFIX}/openfinance/accounts")
def openfinance_save_account(data: SavePluggyAccountRequest, db: Session = Depends(get_db),
                              current_user: User = Depends(get_current_user)):
    existing = db.query(PluggyAccount).filter(
        PluggyAccount.pluggy_account_id == data.pluggy_account_id).first()
    if existing:
        existing.payment_method_id = data.payment_method_id
        existing.item_id = data.item_id
        db.commit()
        return {"id": existing.id}
    acct = PluggyAccount(user_id=current_user.id, item_id=data.item_id,
                         pluggy_account_id=data.pluggy_account_id,
                         account_name=data.account_name, account_type=data.account_type,
                         payment_method_id=data.payment_method_id)
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return {"id": acct.id}


@app.delete(f"{settings.API_V1_PREFIX}/openfinance/accounts/{{account_id}}")
def openfinance_delete_account(account_id: int, db: Session = Depends(get_db),
                                current_user: User = Depends(get_current_user)):
    acct = db.query(PluggyAccount).filter(PluggyAccount.id == account_id,
                                           PluggyAccount.user_id == current_user.id).first()
    if not acct:
        raise HTTPException(status_code=404, detail="Conta não encontrada.")
    db.delete(acct)
    db.commit()
    return {"ok": True}


@app.get(f"{settings.API_V1_PREFIX}/openfinance/transactions")
def openfinance_transactions(account_id: int, date_from: str = None, date_to: str = None,
                              db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    acct = db.query(PluggyAccount).filter(PluggyAccount.id == account_id,
                                           PluggyAccount.user_id == current_user.id).first()
    if not acct:
        raise HTTPException(status_code=404, detail="Conta não encontrada.")
    try:
        import requests as _req
        from datetime import date as _date, datetime as _dt
        api_key = _pluggy_api_key()
        df = date_from or _date.today().replace(day=1).isoformat()
        dt = date_to or _date.today().isoformat()

        all_txns = []
        headers = {"X-API-KEY": api_key, "Accept": "application/json"}
        cursor = None
        for _ in range(10):
            params = {"accountId": acct.pluggy_account_id, "dateFrom": df, "dateTo": dt}
            if cursor:
                params["after"] = cursor
            r = _req.get("https://api.pluggy.ai/v2/transactions", headers=headers, params=params, timeout=30)
            if not r.ok:
                raise HTTPException(status_code=500, detail=f"Pluggy API: {r.status_code} — {r.text}")
            page = r.json()
            all_txns.extend(page.get("results", []))
            cursor = page.get("next")
            if not cursor:
                break

        # IDs já importados via pluggy_transaction_id
        from sqlalchemy import text as _text
        from decimal import Decimal as _Dec
        imported = set()
        for row in db.execute(_text("SELECT pluggy_transaction_id FROM expenses WHERE pluggy_transaction_id IS NOT NULL")).fetchall():
            imported.add(row[0])
        for row in db.execute(_text("SELECT pluggy_transaction_id FROM incomes WHERE pluggy_transaction_id IS NOT NULL")).fetchall():
            imported.add(row[0])

        # Duplicatas por (valor, data, método de pagamento)
        # Para despesas parceladas, comparar pelo valor da PARCELA (installment_amount),
        # não pelo total — o Pluggy retorna o valor de cada parcela individualmente.
        dup_keys = set()
        if acct.payment_method_id:
            rows = db.execute(_text("""
                SELECT
                    CASE WHEN e.installments > 1
                         THEN COALESCE(
                             (SELECT CAST(s.installment_amount AS numeric)
                              FROM expense_splits s
                              WHERE s.expense_id = e.id AND s.installment_number = 1
                              LIMIT 1),
                             e.total_amount / e.installments
                         )
                         ELSE e.total_amount
                    END AS check_amount,
                    e.expense_date::text
                FROM expenses e
                WHERE e.payment_method_id = :pm AND e.pluggy_transaction_id IS NULL
            """), {"pm": acct.payment_method_id}).fetchall()
            for r in rows:
                dup_keys.add((f"{float(r[0]):.2f}", str(r[1])))

        def _is_dup(tx, override_amt=None):
            if acct.payment_method_id is None:
                return False
            amt = f"{float(override_amt if override_amt is not None else tx.get('amount') or 0):.2f}"
            dt = str(tx.get("date", ""))[:10]
            return (amt, dt) in dup_keys

        import re as _re

        def _enrich(tx):
            pd = tx.get("paymentData") or {}
            cm = pd.get("creditCardMetadata") or pd.get("creditData") or {}
            inst_n   = cm.get("installmentNumber")
            inst_tot = cm.get("totalInstallments")
            inst_a   = cm.get("installmentAmount")
            # Fallback: parse "NN/MM" from description when creditCardMetadata absent
            if not (inst_n and inst_tot):
                m = _re.search(r'(\d{1,2})/(\d{1,2})$', tx.get("description", "").strip())
                if m:
                    a, b = int(m.group(1)), int(m.group(2))
                    if 1 <= a <= b <= 99:
                        inst_n, inst_tot = a, b
            currency = tx.get("currencyCode") or "BRL"
            raw_amt  = float(tx.get("amount") or 0)
            acct_amt = tx.get("amountInAccountCurrency")
            brl_amt  = float(acct_amt) if acct_amt is not None else raw_amt
            imp_amt  = float(inst_a) if inst_a is not None else brl_amt
            base     = _re.sub(r'\s*\d{1,2}/\d{1,2}$', '', tx.get("description", "")).strip()
            return {"tx": tx, "inst_n": inst_n, "inst_tot": inst_tot,
                    "imp_amt": imp_amt, "brl_amt": brl_amt, "raw_amt": raw_amt,
                    "currency": currency, "base_desc": base}

        enriched = [_enrich(tx) for tx in all_txns]

        # Deduplicate installment series: show only the first unimported installment per purchase
        series = {}  # (base_desc, inst_tot, amt, date) → sorted indices
        solo   = []
        for i, e in enumerate(enriched):
            if e["inst_n"] and e["inst_tot"] and e["inst_tot"] > 1:
                k = (e["base_desc"], e["inst_tot"],
                     f"{e['raw_amt']:.2f}", str(e["tx"].get("date",""))[:10])
                series.setdefault(k, []).append(i)
            else:
                solo.append(i)

        keep = set(solo)
        for idxs in series.values():
            idxs.sort(key=lambda i: enriched[i]["inst_n"] or 0)
            first_unimported = next(
                (i for i in idxs if str(enriched[i]["tx"].get("id","")) not in imported), None)
            keep.add(first_unimported if first_unimported is not None else idxs[-1])

        # Detect in-list foreign-currency duplicates: flag the foreign one when a BRL
        # version with the same BRL amount and date already exists in the list
        brl_keys = {(f"{enriched[i]['brl_amt']:.2f}", str(enriched[i]["tx"].get("date",""))[:10])
                    for i in keep if enriched[i]["currency"] == "BRL"}

        def _build_result(i):
            e  = enriched[i]
            tx = e["tx"]
            tx_id   = str(tx.get("id", ""))
            already = tx_id in imported
            is_fx_dup = (e["currency"] != "BRL" and
                         (f"{e['brl_amt']:.2f}", str(tx.get("date",""))[:10]) in brl_keys)
            # Use imp_amt (installment amount in BRL) for dup check so parcelada
            # expenses are matched by their per-installment value, not the total
            dup = not already and (_is_dup(tx, override_amt=e["imp_amt"]) or is_fx_dup)
            return {
                "id": tx_id,
                "description": tx.get("description", ""),
                "amount": e["raw_amt"],
                "brl_amount": e["brl_amt"],
                "import_amount": e["imp_amt"],
                "currency_code": e["currency"],
                "date": str(tx.get("date", ""))[:10],
                "type": str(tx.get("type", "DEBIT")),
                "installment_number": e["inst_n"],
                "total_installments": e["inst_tot"],
                "already_imported": already,
                "possible_duplicate": dup,
            }

        return {"transactions": [_build_result(i) for i in sorted(keep)]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro ao buscar transações: {e}")


class ImportExpenseRequest(BaseModel):
    pluggy_transaction_id: str
    description: str
    amount: float
    expense_date: str
    category_id: int
    split_profile_id: int
    paid_by_user_id: Optional[int] = None
    payment_method_id: Optional[int] = None
    notes: Optional[str] = None

@app.post(f"{settings.API_V1_PREFIX}/openfinance/import/expense")
def openfinance_import_expense(data: ImportExpenseRequest, db: Session = Depends(get_db),
                                current_user: User = Depends(get_current_user)):
    from sqlalchemy import text as _text
    from datetime import date as _date
    if db.execute(_text("SELECT id FROM expenses WHERE pluggy_transaction_id = :t"),
                  {"t": data.pluggy_transaction_id}).fetchone():
        raise HTTPException(status_code=409, detail="Transação já importada.")
    from decimal import Decimal as _Dec
    exp = ExpenseService.create_expense(
        db,
        paid_by_user_id=data.paid_by_user_id or current_user.id,
        category_id=data.category_id,
        split_profile_id=data.split_profile_id,
        description=data.description,
        total_amount=_Dec(str(data.amount)),
        expense_date=_date.fromisoformat(data.expense_date),
        notes=data.notes,
        payment_method_id=data.payment_method_id,
        created_by_user_id=current_user.id,
    )
    db.execute(_text("UPDATE expenses SET pluggy_transaction_id = :t WHERE id = :id"),
               {"t": data.pluggy_transaction_id, "id": exp.id})
    db.commit()
    return {"id": exp.id}


class ImportIncomeRequest(BaseModel):
    pluggy_transaction_id: str
    description: str
    amount: float
    income_date: str
    notes: Optional[str] = None

@app.post(f"{settings.API_V1_PREFIX}/openfinance/import/income")
def openfinance_import_income(data: ImportIncomeRequest, db: Session = Depends(get_db),
                               current_user: User = Depends(get_current_user)):
    from sqlalchemy import text as _text
    from datetime import date as _date
    if db.execute(_text("SELECT id FROM incomes WHERE pluggy_transaction_id = :t"),
                  {"t": data.pluggy_transaction_id}).fetchone():
        raise HTTPException(status_code=409, detail="Transação já importada.")
    inc = Income(description=data.description, amount=data.amount,
                 income_date=_date.fromisoformat(data.income_date), notes=data.notes,
                 user_id=current_user.id, pluggy_transaction_id=data.pluggy_transaction_id)
    db.add(inc)
    db.commit()
    db.refresh(inc)
    return {"id": inc.id}


@app.post(f"{settings.API_V1_PREFIX}/admin/ipca/ingest")
def trigger_ipca_ingest(current_user: User = Depends(get_current_user)):
    """Manually trigger IPCA data ingestion — admin only"""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores.")
    import subprocess, sys as _sys, os as _os
    script = _os.path.join(_os.path.dirname(__file__), "ipca_ingest.py")
    try:
        result = subprocess.run(
            [_sys.executable, script],
            capture_output=True, text=True, timeout=120
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Timeout ao executar ingestão IPCA.")
    if result.returncode != 0:
        raise HTTPException(status_code=500, detail=result.stderr.strip() or "Script falhou.")
    return {"ok": True, "output": result.stdout.strip()}
