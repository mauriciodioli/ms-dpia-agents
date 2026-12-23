"""Usuario activo, leído en una transacción corta del gestor.

Devuelve datos simples y suelta la conexión enseguida: quien llame a otro servicio por HTTP después no la retiene.
"""
from typing import NamedTuple, Optional

from sqlalchemy import select

from model.usuario import Usuario
from utils.db_session import get_db_session


class ActiveUser(NamedTuple):
    id: int
    correo_electronico: str
    roll: Optional[str]


def active_user(user_id):
    if type(user_id) is not int:
        return None
    with get_db_session() as session:
        row = session.execute(select(Usuario.id, Usuario.correo_electronico, Usuario.roll).where(
            Usuario.id == user_id, Usuario.activo.is_(True))).first()
        return ActiveUser(*row) if row else None
