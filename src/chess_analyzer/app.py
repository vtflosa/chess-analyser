"""Point d'assemblage de l'application.

Pour l'instant, affiche simplement le nom et la version. À terme, ce module
assemblera les modules du cœur et créera la fenêtre Qt.
"""

from chess_analyzer import __version__


def main(argv: list[str] | None = None) -> int:
    """Lance l'application et renvoie le code de sortie."""
    print(f"Analyseur de parties d'échecs v{__version__}")
    return 0
