class StackctlError(Exception):
    """Erro esperado, exibido ao usuário sem traceback."""


class ConfigError(StackctlError):
    """Configuração inválida ou ausente."""


class SystemNotFoundError(StackctlError):
    """Sistema pedido não existe na configuração."""
