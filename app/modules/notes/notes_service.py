from sqlalchemy.orm import Session

from app.modules.notes.notes_model import Note
from app.modules.notes.notes_repository import NoteRepository


class NoteNotFoundError(Exception):
    pass


class NoteValidationError(Exception):
    pass


class NoteService:
    def __init__(self, db: Session):
        self._db = db
        self._repo = NoteRepository(db)

    def list(self, shop_id: int, page: int, page_size: int, search: str | None) -> tuple[list[Note], int]:
        page = max(page, 1)
        page_size = min(max(page_size, 1), 100)
        return self._repo.list_paginated(shop_id, page, page_size, search)

    def get(self, shop_id: int, note_id: int) -> Note:
        note = self._repo.get_by_id(shop_id, note_id)
        if not note:
            raise NoteNotFoundError("Note introuvable")
        return note

    def create(self, shop_id: int, title: str, content: str) -> Note:
        title = (title or "").strip()
        content = (content or "").strip()
        if not title:
            raise NoteValidationError("Le titre de la note est requis")
        if not content:
            raise NoteValidationError("Le contenu de la note est requis")
        note = Note(shop_id=shop_id, title=title, content=content)
        return self._repo.save_new(note)

    def update(self, shop_id: int, note_id: int, title: str | None, content: str | None) -> Note:
        # title/content=None signifie "champ non fourni, ne pas toucher" — le routeur
        # ne passe la valeur que si la clé était présente dans le payload
        # (payload.model_dump(exclude_unset=True)).
        note = self.get(shop_id, note_id)
        if title is not None:
            title = title.strip()
            if not title:
                raise NoteValidationError("Le titre de la note est requis")
            note.title = title
        if content is not None:
            content = content.strip()
            if not content:
                raise NoteValidationError("Le contenu de la note est requis")
            note.content = content
        return self._repo.save(note)

    def delete(self, shop_id: int, note_id: int) -> None:
        note = self.get(shop_id, note_id)
        self._repo.delete(note)
