"""Interface : fenêtre pywebview + pages web (`web/`), avec l'échiquier chessground.

Seul `app.py` importe `webview`. `api.py` (appelé depuis JavaScript) et les modules de
conversion sont du Python pur, testables sans fenêtre. Le JavaScript ne contient aucune
logique d'échecs : Python calcule les positions, le JS les affiche.

Importer depuis les sous-modules : ce paquet ne réexporte rien.
"""
