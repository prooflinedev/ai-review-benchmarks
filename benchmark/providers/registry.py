"""Simple provider registry."""


class DuplicateProviderError(ValueError):
    """Raised when a provider name is already registered."""


class UnknownProviderError(KeyError):
    """Raised when a provider name is not registered."""


class ProviderRegistry:
    def __init__(self):
        self._providers = {}

    def register(self, provider):
        if provider.name in self._providers:
            raise DuplicateProviderError(
                f"Provider {provider.name} is already registered."
            )
        self._providers[provider.name] = provider

    def get(self, name):
        try:
            return self._providers[name]
        except KeyError as error:
            raise UnknownProviderError(name) from error

    def list(self):
        return sorted(self._providers)
