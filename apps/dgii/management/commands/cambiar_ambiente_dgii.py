"""Comando explícito para cambiar el ambiente no productivo DGII de la instancia."""
import getpass

from django.core.management.base import BaseCommand, CommandError

from dgii.exceptions import CandadoAmbienteError
from dgii.utils.ambientes import cambiar_ambiente_instancia


class Command(BaseCommand):
    help = (
        "Cambia el candado de ambiente DGII de la instancia entre 'testecf' y 'certecf'. "
        "Requiere --motivo y --confirmar. Nunca permite pasar de o hacia 'ecf' o 'simulado'."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "destino",
            type=str,
            help="Ambiente destino dentro de la clase no productiva: 'testecf' o 'certecf'.",
        )
        parser.add_argument(
            "--motivo",
            type=str,
            required=True,
            help="Motivo auditado del cambio de ambiente.",
        )
        parser.add_argument(
            "--confirmar",
            action="store_true",
            default=False,
            help="Confirmación explícita obligatoria para ejecutar el cambio.",
        )
        parser.add_argument(
            "--ejecutado-por",
            type=str,
            default="",
            help="Identificador del operador (opcional; por defecto usuario del sistema).",
        )

    def handle(self, *args, **options):
        destino = options["destino"]
        motivo = options["motivo"]
        confirmar = options["confirmar"]
        ejecutado_por = options["ejecutado_por"] or getpass.getuser()

        try:
            anterior, nuevo = cambiar_ambiente_instancia(
                destino,
                motivo=motivo,
                confirmar=confirmar,
                ejecutado_por=ejecutado_por,
            )
        except CandadoAmbienteError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"Ambiente DGII de la instancia actualizado: {anterior} -> {nuevo}."
            )
        )
        self.stdout.write(
            self.style.WARNING(
                f"ADVERTENCIA: Tokens activos de '{anterior}' desactivados. "
                f"Verifique los secuenciales e-NCF autorizados y los certificados digitales "
                f"configurados antes de emitir en '{nuevo}'. "
                f"Debe reiniciar Gunicorn, Celery worker y Celery beat tras el cambio "
                f"(la caché del candado de ambiente es por proceso)."
            )
        )
