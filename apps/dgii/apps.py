from django.apps import AppConfig


class DgiiConfig(AppConfig):
    name = "dgii"

    def ready(self):
        from dgii.utils.ambientes import validar_configuracion_dgii
        import dgii.checks  # noqa: F401

        # Solo valida variables de entorno (sin consultar la base de datos).
        validar_configuracion_dgii()
