"""Clés API des fournisseurs de LLM, dans le trousseau du système (`keyring`).

Sous Linux Mint : GNOME Keyring (Secret Service). Les clés ne sont jamais écrites en
clair ni renvoyées à l'interface. Pour le développement, une variable d'environnement
(`GEMINI_API_KEY`…) est utilisée si le trousseau n'a pas de clé.

Claude Code (`CLAUDE_CODE`) n'a pas de clé : il passe par l'abonnement claude.ai de la
commande `claude` installée (voir `coach/claude_code.py`).
"""

import os
import sys
import time
from dataclasses import dataclass
from typing import Protocol

SERVICE = "chess-analyzer"
# Trousseau indisponible (absent, resté verrouillé) : on ne le redemande pas avant cette durée.
# Chaque lecture ferait réapparaître la fenêtre de mot de passe du trousseau.
KEYRING_RETRY_S = 300.0


@dataclass(frozen=True, slots=True)
class Provider:
    """Fournisseur de LLM : identifiant (= nom dans le trousseau), libellé, où obtenir la clé.

    `needs_key` faux : pas de clé API (Claude Code, abonnement) ; `key_url` mène alors à
    la page d'installation.
    """

    id: str
    label: str
    key_url: str
    env_var: str
    needs_key: bool = True


CLAUDE_CODE = "claude-code"
ANTHROPIC = "anthropic"

PROVIDERS: tuple[Provider, ...] = (
    Provider(
        CLAUDE_CODE,
        "Claude Code (abonnement)",
        "https://code.claude.com/docs/en/setup",
        "",
        needs_key=False,
    ),
    Provider(
        ANTHROPIC,
        "Claude (clé API)",
        "https://console.anthropic.com/settings/keys",
        "ANTHROPIC_API_KEY",
    ),
    Provider("gemini", "Gemini (Google)", "https://aistudio.google.com/apikey", "GEMINI_API_KEY"),
    Provider("groq", "Groq", "https://console.groq.com/keys", "GROQ_API_KEY"),
)
PROVIDER_IDS = {p.id for p in PROVIDERS}


def provider(provider_id: str) -> Provider:
    """Fournisseur connu ; `ValueError` sinon."""
    for p in PROVIDERS:
        if p.id == provider_id:
            return p
    raise ValueError(f"Fournisseur inconnu : {provider_id}")


class KeyStore(Protocol):
    """Stockage des clés API, par fournisseur."""

    def get(self, provider_id: str) -> str | None: ...

    def set(self, provider_id: str, key: str) -> None: ...

    def delete(self, provider_id: str) -> None: ...

    def has(self, provider_id: str) -> bool: ...


class MemoryKeyStore:
    """Clés en mémoire (tests)."""

    def __init__(self, keys: dict[str, str] | None = None) -> None:
        self._keys = dict(keys or {})

    def get(self, provider_id: str) -> str | None:
        return self._keys.get(provider_id)

    def set(self, provider_id: str, key: str) -> None:
        self._keys[provider_id] = key

    def delete(self, provider_id: str) -> None:
        self._keys.pop(provider_id, None)

    def has(self, provider_id: str) -> bool:
        return bool(self.get(provider_id))


class KeyringStore:
    """Clés dans le trousseau du système, repli sur les variables d'environnement."""

    def __init__(self, service: str = SERVICE) -> None:
        self._service = service
        self._unavailable_since: float | None = None

    def get(self, provider_id: str) -> str | None:
        p = provider(provider_id)
        if not p.needs_key:
            return None
        return self._stored(p.id) or (os.environ.get(p.env_var) if p.env_var else None) or None

    def _stored(self, provider_id: str) -> str | None:
        """Clé du trousseau. Trousseau absent ou resté verrouillé : `None`, comme sans clé (sinon
        ⚙ Paramètres ne s'ouvrait pas et Claude Code, sans clé, ne répondait pas non plus)."""
        import keyring

        since = self._unavailable_since
        if since is not None and time.monotonic() - since < KEYRING_RETRY_S:
            return None
        try:
            key = keyring.get_password(self._service, provider_id)
        except Exception as exc:  # noqa: BLE001 — KeyringError, ou celles de D-Bus selon le système
            self._unavailable_since = time.monotonic()
            print(f"Trousseau indisponible : {exc}", file=sys.stderr)
            return None
        self._unavailable_since = None
        return key

    def set(self, provider_id: str, key: str) -> None:
        import keyring
        from keyring.errors import KeyringError

        if not provider(provider_id).needs_key:
            raise ValueError(f"{provider(provider_id).label} n'a pas de clé API")
        key = key.strip()
        if not key:
            self.delete(provider_id)
            return
        try:
            keyring.set_password(self._service, provider(provider_id).id, key)
        except KeyringError as exc:
            raise RuntimeError(f"Trousseau du système indisponible : {exc}") from exc
        self._unavailable_since = None

    def delete(self, provider_id: str) -> None:
        import keyring
        from keyring.errors import KeyringError, PasswordDeleteError

        try:
            keyring.delete_password(self._service, provider(provider_id).id)
        except PasswordDeleteError:
            pass  # déjà absente
        except KeyringError as exc:
            raise RuntimeError(f"Trousseau du système indisponible : {exc}") from exc

    def has(self, provider_id: str) -> bool:
        return bool(self.get(provider_id))
