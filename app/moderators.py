"""Concedeix, retira i llista la condició de moderador.

Cap ruta de l'API pot modificar `users.is_moderator`. Aquesta ordre s'executa
dins del contenidor del backend, de manera que només qui té accés al servidor
decideix qui modera:

    docker compose exec backend python -m app.moderators grant <correu>
    docker compose exec backend python -m app.moderators revoke <correu>
    docker compose exec backend python -m app.moderators list

Acaba amb codi 1 si el correu no correspon a cap usuari registrat.
"""
import argparse
import sys
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.user import User


def set_moderator(db: Session, email: str, is_moderator: bool) -> bool:
    """Canvia la condició de l'usuari; retorna `False` si el correu no existeix.

    No fa `commit()`: la transacció és de qui la crida.
    """
    # Els correus es desen en minúscules.
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        return False
    user.is_moderator = is_moderator
    return True


def moderator_emails(db: Session) -> list[str]:
    return list(
        db.scalars(select(User.email).where(User.is_moderator).order_by(User.email))
    )


def main(
    argv: Sequence[str] | None = None,
    session_factory: Callable[[], Session] = SessionLocal,
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.moderators",
        description="Gestiona quins usuaris són moderadors.",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for action, text in (
        ("grant", "Converteix l'usuari en moderador."),
        ("revoke", "Retira la condició de moderador a l'usuari."),
    ):
        actions.add_parser(action, help=text).add_argument("email")
    actions.add_parser("list", help="Mostra els correus dels moderadors.")
    args = parser.parse_args(argv)

    with session_factory() as db:
        if args.action == "list":
            for email in moderator_emails(db):
                print(email)
            return 0
        if not set_moderator(db, args.email, args.action == "grant"):
            print(f"No hi ha cap usuari amb el correu {args.email}", file=sys.stderr)
            return 1
        db.commit()
    print(
        f"{args.email} és moderador"
        if args.action == "grant"
        else f"{args.email} ja no és moderador"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
