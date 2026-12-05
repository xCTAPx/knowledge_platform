from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.v1.endpoints.files import FileOut
from app.api.v1.paging import Page, page_limit, sliced
from app.core.database import get_db
from app.core.jobs import queue_drop_file, queue_drop_note, queue_index_file, queue_index_note
from app.core.security import require_auth
from app.core.throttle import guard_library
from app.core.uploads import file_response, store_upload, unlink
from app.core.vectors import conceal, reveal
from app.models.file import File
from app.models.note import Note
from app.models.user import User

router = APIRouter()
FILE_LIMIT = 5


class NoteIn(BaseModel):
    title: str
    content: str = ""
    tags: list[str] = []


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    content: str
    tags: list[str]
    created_at: datetime
    index_status: Literal["pending", "ready", "failed"]
    files: list[FileOut] = []


def _owned(note_id: int, user: User, db: Session) -> Note:
    note = db.get(Note, note_id)
    if not note or note.user_id != user.id:
        raise HTTPException(404, "Note not found")
    return note


@router.get("/notes", response_model=Page[NoteOut])
def list_notes(
    before_id: int | None = None,
    limit: int = Depends(page_limit),
    user: User = Depends(require_auth),
    db: Session = Depends(get_db),
):
    q = select(Note).where(Note.user_id == user.id)
    if before_id is not None:
        q = q.where(Note.id < before_id)
    rows = db.scalars(q.options(selectinload(Note.files)).order_by(Note.id.desc()).limit(limit + 1)).all()
    items, has_more = sliced(rows, limit)
    return Page(items=items, has_more=has_more)


@router.post("/notes", response_model=NoteOut)
def create_note(data: NoteIn, user: User = Depends(require_auth), db: Session = Depends(get_db)):
    guard_library(user.id)
    note = Note(user_id=user.id, title=data.title, content=data.content, tags=data.tags, files=[])
    queue_index_note(note, db)
    return note


@router.put("/notes/{note_id}", response_model=NoteOut)
def update_note(note_id: int, data: NoteIn, user: User = Depends(require_auth), db: Session = Depends(get_db)):
    note = _owned(note_id, user, db)
    guard_library(user.id)
    note.title = data.title
    note.content = data.content
    note.tags = data.tags
    queue_index_note(note, db)
    return note


@router.delete("/notes/{note_id}")
def delete_note(note_id: int, user: User = Depends(require_auth), db: Session = Depends(get_db)):
    note = _owned(note_id, user, db)
    file_ids: list[int] = []
    conceal(user.id, "note", note_id)
    try:
        for item in list(note.files):
            file_ids.append(item.id)
            conceal(user.id, "file", item.id)
            unlink(item.stored)
            db.delete(item)
        db.delete(note)
        queue_drop_note(user.id, note_id, file_ids, db)
        db.commit()
    except Exception:
        reveal(user.id, "note", note_id)
        for file_id in file_ids:
            reveal(user.id, "file", file_id)
        raise


@router.post("/notes/{note_id}/files", response_model=FileOut)
def add_file(note_id: int, file: UploadFile, user: User = Depends(require_auth), db: Session = Depends(get_db)):
    note = _owned(note_id, user, db)
    attached = db.scalar(select(func.count()).select_from(File).where(File.note_id == note.id)) or 0
    if attached >= FILE_LIMIT:
        raise HTTPException(400, "A note can have at most 5 files")
    guard_library(user.id)
    name, stored = store_upload(file)
    row = File(user_id=user.id, note_id=note.id, name=name, stored=stored)
    queue_index_file(row, db)
    return row


@router.get("/notes/{note_id}/files/{file_id}")
def get_file(note_id: int, file_id: int, user: User = Depends(require_auth), db: Session = Depends(get_db)):
    note = _owned(note_id, user, db)
    row = db.get(File, file_id)
    if not row or row.note_id != note.id:
        raise HTTPException(404, "File not found")
    return file_response(row.stored, row.name)


@router.delete("/notes/{note_id}/files/{file_id}")
def delete_file(note_id: int, file_id: int, user: User = Depends(require_auth), db: Session = Depends(get_db)):
    note = _owned(note_id, user, db)
    row = db.get(File, file_id)
    if not row or row.note_id != note.id:
        raise HTTPException(404, "File not found")
    target = row.id
    conceal(user.id, "file", target)
    try:
        unlink(row.stored)
        db.delete(row)
        queue_drop_file(user.id, target, db)
        db.commit()
    except Exception:
        reveal(user.id, "file", target)
        raise
