"""users/split_profiles/targets.emoji: VARCHAR(64) para ícones da galeria (hgi:NomeDoIcone)

Revision ID: 0009
Revises: 0008
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0009"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("users", "split_profiles", "targets")


def upgrade() -> None:
    for t in _TABLES:
        op.execute(f"ALTER TABLE {t} ALTER COLUMN emoji TYPE VARCHAR(64)")


def downgrade() -> None:
    # Ícones da galeria não cabem em 10 caracteres: volta para o emoji padrão de cada tabela
    defaults = {"users": "👤", "split_profiles": "⚖️", "targets": "🎯"}
    for t in _TABLES:
        op.execute(f"UPDATE {t} SET emoji = '{defaults[t]}' WHERE emoji LIKE 'hgi:%'")
        op.execute(f"ALTER TABLE {t} ALTER COLUMN emoji TYPE VARCHAR(10)")
