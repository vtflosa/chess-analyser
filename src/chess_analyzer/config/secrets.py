"""Clés API des fournisseurs de LLM, dans le trousseau du système (`keyring`).

Sous Linux Mint : GNOME Keyring (Secret Service). Les clés ne sont jamais écrites en
clair ni renvoyées à l'interface. Pour le développement, une variable d'environnement
(`GEMINI_API_KEY`…) est utilisée si le trousseau n'a pas de clé.
"""

import os
from dataclasses import dataclass
from typing import Protocol

SERVICE = "chess-analyzer"


@dataclass(frozen=True, slots=True)
class Provider:
    """Fournisseur de LLM : identifiant (= nom dans le trousseau), libellé, où obtenir la clé."""

    id: str
    label: str
    key_url: str
    env_var: str


PROVIDERS: tuple[Provider, ...] = (
    Provider("gemini", "Gemini (Google)", "https://aistudio.google.com/apikey", "GEMINI_API_KEY"),
    Provider("mistral", "Mistral", "https://console.mistral.ai/api-keys", "MISTRAL_API_KEY"),
    Provider("groq", "Groq", "https://console.groq.com/keys", "GROQ_API_KEY"),
    Provider(
        "anthropic",
        "Claude (Anthropic)",
        "https://console.anthropic.com/settings/keys",
        "ANTHROPIC_API_KEY",
    ),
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

    def get(self, provider_id: str) -> str | None:
        import keyring

        key = keyring.get_password(self._service, provider(provider_id).id)
        return key or os.environ.get(provider(provider_id).env_var) or None

    def set(self, provider_id: str, key: str) -> None:
        import keyring

        key = key.strip()
        if not key:
            self.delete(provider_id)
            return
        keyring.set_password(self._service, provider(provider_id).id, key)

    def delete(self, provider_id: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        try:
            keyring.delete_password(self._service, provider(provider_id).id)
        except PasswordDeleteError:
            pass  # déjà absente

    def has(self, provider_id: str) -> bool:
        return bool(self.get(provider_id))
