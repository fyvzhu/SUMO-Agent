from sqlalchemy import String, Text
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column
from backend.model.base import Base


class DialogueStateRecord(Base):
    __tablename__ = 'dialogue_states'
    sender_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    state_json: Mapped[str] = mapped_column(
        Text().with_variant(LONGTEXT(), 'mysql'), nullable=False,
    )
