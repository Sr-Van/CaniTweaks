"""Adaptador de Ponto de Restauração do Windows via PowerShell."""
import logging

from app.adapters.errors import SystemOperationError
from app.adapters.process_runner import CommandRunner
from app.domain.result import Result
from app.ports.restore_port import RestorePointPort

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 180
_MARKER = "RESTORE_POINT:"

# O Checkpoint-Computer retorna sucesso mesmo quando NÃO cria o ponto (o Windows limita a um
# ponto a cada 24h e só emite um aviso). Por isso o script compara o maior SequenceNumber antes e
# depois e informa o resultado real numa linha marcada com RESTORE_POINT:.
_SCRIPT_TEMPLATE = """
$ErrorActionPreference = 'Stop'
Enable-ComputerRestore -Drive ($env:SystemDrive + '\\')
$before = (@(Get-ComputerRestorePoint) | Measure-Object -Property SequenceNumber -Maximum).Maximum
Checkpoint-Computer -Description '{description}' -RestorePointType MODIFY_SETTINGS -WarningAction SilentlyContinue
$points = @(Get-ComputerRestorePoint)
$after = ($points | Measure-Object -Property SequenceNumber -Maximum).Maximum
if ($after -gt $before) {{ 'RESTORE_POINT:CREATED' }}
elseif ($points.Count -gt 0) {{
    $last = $points | Sort-Object SequenceNumber | Select-Object -Last 1
    try {{ $when = $last.ConvertToDateTime($last.CreationTime).ToString('dd/MM/yyyy HH:mm') }} catch {{ $when = '' }}
    'RESTORE_POINT:EXISTING:' + $when
}}
else {{ 'RESTORE_POINT:NOT_CREATED' }}
"""


def build_script(description: str) -> str:
    """Monta o script PowerShell, escapando a descrição para uma string entre aspas simples."""
    return _SCRIPT_TEMPLATE.format(description=description.replace("'", "''"))


class SystemRestoreAdapter(RestorePointPort):
    """Cria pontos de restauração com Checkpoint-Computer e confirma que foram realmente criados."""

    def __init__(self, runner: CommandRunner):
        self._runner = runner

    def create_restore_point(self, description: str) -> Result:
        try:
            result = self._runner.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-Command", build_script(description)],
                timeout=_TIMEOUT_SECONDS,
            )
        except SystemOperationError as exc:
            return Result.failure(str(exc))

        if not result.ok:
            logger.warning("Falha ao criar ponto de restauração: %s", result.output)
            return Result.failure(result.output or "Não foi possível criar o ponto de restauração.")
        return self._interpret(result.stdout)

    @staticmethod
    def _interpret(stdout: str) -> Result:
        status = next(
            (line.strip()[len(_MARKER):] for line in stdout.splitlines() if line.strip().startswith(_MARKER)),
            "",
        )
        if status == "CREATED":
            return Result.success("Ponto de restauração criado.")
        if status.startswith("EXISTING:"):
            when = status[len("EXISTING:"):].strip()
            recent = f" O mais recente é de {when}." if when else ""
            logger.warning("Ponto de restauração não criado (limite do Windows).%s", recent)
            return Result.failure(
                "o Windows não criou um ponto novo (ele permite no máximo um a cada 24 horas)." + recent
            )
        logger.warning("Ponto de restauração não criado. Saída: %s", stdout.strip())
        return Result.failure(
            "o Windows não criou o ponto de restauração. Verifique se a Proteção do Sistema está ativada."
        )
