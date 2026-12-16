"""Scope configuration API endpoints.

Управление областью загрузки данных из Jira:
- scope_projects: какие проекты Jira разрешены для загрузки
- scope_roots: корневые эпики/задачи для авто-раскладки по категориям
- category_overrides: точечные переопределения категорий
"""

from typing import Optional, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import ScopeProject
from app.repositories.base import BaseRepository


router = APIRouter()


# === Request/Response schemas ===

class ScopeProjectBatchRequest(BaseModel):
    """Batch-добавление/удаление проектов из scope."""
    add: List[str] = []
    remove: List[str] = []


class ScopeProjectBatchResponse(BaseModel):
    added: int = 0
    removed: int = 0


class ScopeProjectResponse(BaseModel):
    id: str
    jira_project_key: str
    jira_project_id: Optional[str] = None
    is_enabled: bool

    class Config:
        from_attributes = True


# === Scope Projects ===

@router.get("/projects", response_model=List[ScopeProjectResponse])
def list_scope_projects(db: Session = Depends(get_db)):
    """Список разрешённых проектов Jira для загрузки."""
    repo = BaseRepository(ScopeProject, db)
    return repo.get_all(limit=1000)


@router.post("/projects/batch", response_model=ScopeProjectBatchResponse)
def batch_scope_projects(
    data: ScopeProjectBatchRequest,
    db: Session = Depends(get_db),
):
    """Добавить и/или удалить несколько проектов за один запрос."""
    repo = BaseRepository(ScopeProject, db)
    added = 0
    removed = 0

    for key in data.add:
        if not repo.get_by_field("jira_project_key", key):
            repo.create({"jira_project_key": key, "is_enabled": True})
            added += 1

    for key in data.remove:
        existing = repo.get_by_field("jira_project_key", key)
        if existing:
            repo.delete(existing)
            removed += 1

    db.commit()
    return ScopeProjectBatchResponse(added=added, removed=removed)


@router.delete("/projects/{project_key}")
def remove_scope_project(
    project_key: str,
    db: Session = Depends(get_db),
):
    """Удалить проект из области загрузки."""
    repo = BaseRepository(ScopeProject, db)
    existing = repo.get_by_field("jira_project_key", project_key)
    if not existing:
        raise HTTPException(status_code=404, detail="Project not found in scope")

    repo.delete(existing)
    db.commit()
    return {"status": "deleted", "project_key": project_key}


# === Scope Roots ===

# === Category Overrides ===
