from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.modules.notes.notes_model import Note


class NoteRepository:
    def __init__(self, db: Session):
        self._db = db

    def list_paginated(self, shop_id: int, page: int, page_size: int, search: str | None) -> tuple[list[Note], int]:
        query = self._db.query(Note).filter(Note.shop_id == shop_id)
        if search:
            pattern = f"%{search}%"
            query = query.filter(
                or_(
                    Note.title.ilike(pattern),
                    Note.content.ilike(pattern),
                    func.to_char(Note.created_at, "DD/MM/YYYY").ilike(pattern),
                    func.to_char(Note.created_at, "YYYY-MM-DD").ilike(pattern),
                )
            )
        total = query.count()
        items = query.order_by(Note.updated_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
        return items, total

    def get_by_id(self, shop_id: int, note_id: int) -> Note | None:
        return self._db.query(Note).filter(Note.id == note_id, Note.shop_id == shop_id).first()

    def save_new(self, note: Note) -> Note:
        self._db.add(note)
        self._db.commit()
        self._db.refresh(note)
        return note

    def save(self, note: Note) -> Note:
        self._db.commit()
        self._db.refresh(note)
        return note

    def delete(self, note: Note) -> None:
        self._db.delete(note)
        self._db.commit()
