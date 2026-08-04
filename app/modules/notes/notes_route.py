from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.db.session import get_db
from app.modules.identity.identity_model import User
from app.modules.notes.notes_dto import NoteCreate, NoteListOut, NoteOut, NoteUpdate
from app.modules.notes.notes_mapper import to_note_out
from app.modules.notes.notes_service import NoteNotFoundError, NoteService, NoteValidationError

router = APIRouter(prefix="/notes", tags=["notes"])


@router.get("", response_model=NoteListOut)
def list_notes(
    page: int = 1,
    page_size: int = 10,
    search: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)

    items, total = NoteService(db).list(current_user.shop_id, page, page_size, search)
    total_pages = max((total + page_size - 1) // page_size, 1)

    return NoteListOut(
        items=[to_note_out(n) for n in items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.post("", response_model=NoteOut, status_code=201)
def create_note(payload: NoteCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    try:
        note = NoteService(db).create(current_user.shop_id, payload.title, payload.content)
    except NoteValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return to_note_out(note)


@router.get("/{note_id}", response_model=NoteOut)
def get_note(note_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    try:
        note = NoteService(db).get(current_user.shop_id, note_id)
    except NoteNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return to_note_out(note)


@router.patch("/{note_id}", response_model=NoteOut)
def update_note(note_id: int, payload: NoteUpdate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    data = payload.model_dump(exclude_unset=True)
    try:
        note = NoteService(db).update(current_user.shop_id, note_id, data.get("title"), data.get("content"))
    except NoteNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except NoteValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return to_note_out(note)


@router.delete("/{note_id}", status_code=204)
def delete_note(note_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    try:
        NoteService(db).delete(current_user.shop_id, note_id)
    except NoteNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
