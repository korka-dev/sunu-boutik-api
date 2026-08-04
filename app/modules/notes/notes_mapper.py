from app.modules.notes.notes_dto import NoteOut
from app.modules.notes.notes_model import Note


def to_note_out(note: Note) -> NoteOut:
    return NoteOut.model_validate(note)
