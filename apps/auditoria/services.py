from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .models import RegistroAuditoria


def _serializar_json(valor: Any) -> Any:
    if isinstance(valor, Decimal):
        return str(valor)
    if isinstance(valor, (date, datetime)):
        return valor.isoformat()
    if isinstance(valor, dict):
        return {k: _serializar_json(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_serializar_json(v) for v in valor]
    return valor


def registrar_auditoria(
    *,
    accion: str,
    entidad: str,
    entidad_id: int,
    usuario: Any = None,
    motivo: str = "",
    antes: dict[str, Any] | None = None,
    despues: dict[str, Any] | None = None,
) -> RegistroAuditoria:
    user_obj = usuario if (usuario and getattr(usuario, "is_authenticated", False)) else None
    return RegistroAuditoria.objects.create(
        usuario=user_obj,
        accion=accion,
        entidad=entidad,
        entidad_id=entidad_id,
        motivo=motivo,
        antes=_serializar_json(antes) if antes is not None else None,
        despues=_serializar_json(despues) if despues is not None else None,
    )
