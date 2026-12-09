"""GET /api/age/pending — the one age gate the LoRA teacher gate reads (api/services/age_pending.py)."""
import os

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError
from api.services import age_pending as service


def canonical():
    # the flag lists and the owner's pins are read where they are written
    if os.environ.get('KURA_DB_ROLE', 'canonical').lower() != 'canonical':
        raise KuraError(503, 'age_pending_canonical_required', fix='Use the canonical Kura API.')


router = APIRouter(prefix='/api/age', dependencies=[Depends(canonical)])


@router.get('/pending')
async def pending(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        return await service.pending(db)
    except (OSError, ValueError) as exc:
        raise KuraError(503, 'age_sources_unreadable', fix=f'Fix the tag-findings declaration: {str(exc)[:200]}')
