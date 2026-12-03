"""Fluxo de interface compartilhado para operações em lote (progresso, cancelamento e relatório)."""
import threading
from typing import Callable, List

import customtkinter as ctk

from app.domain.batch_report import BatchReport
from app.ui.components.dialogs import BatchReportDialog, ConfirmDialog, InfoDialog
from app.ui.components.progress_panel import ProgressPanel
from app.ui.task_runner import UiTaskRunner
from app.use_cases.batch_runner import CancelCheck, ProgressCallback

# Função que executa o lote recebendo o callback de progresso, a checagem de cancelamento e se o
# usuário já autorizou seguir sem ponto de restauração.
BatchJob = Callable[[ProgressCallback, CancelCheck, bool], BatchReport]

_NO_RESTORE_POINT_TITLE = "Continuar sem ponto de restauração?"
_NO_RESTORE_POINT_MESSAGE = (
    "Nenhuma alteração foi feita ainda. O ponto de restauração não foi criado: {reason}\n\n"
    "Sem ele, a única forma de desfazer é a reversão do próprio app, que restaura os valores "
    "originais de cada otimização. Deseja continuar mesmo assim?"
)


class BatchFlow:
    """Executa um lote em segundo plano e conduz a interface do início ao relatório final."""

    def __init__(
        self,
        view: ctk.CTkFrame,
        tasks: UiTaskRunner,
        on_restart_needed: Callable[[List[str]], None],
        on_request_restart: Callable[[], None],
    ):
        self._view = view
        self._tasks = tasks
        self._on_restart_needed = on_restart_needed
        self._on_request_restart = on_request_restart
        self._cancel_event = threading.Event()
        self.panel = ProgressPanel(view, on_cancel=self._cancel)

    def start(self, job: BatchJob, report_title: str, intro: str, allow_without_restore_point: bool = False) -> bool:
        """Inicia o lote. Retorna False se outra operação já estiver em andamento."""
        self._cancel_event.clear()

        def work() -> BatchReport:
            return job(self._report_progress, self._cancel_event.is_set, allow_without_restore_point)

        started = self._tasks.run_exclusive(
            work,
            lambda report: self._finish(report, job, report_title),
            self._fail,
        )
        if started:
            self.panel.show(intro)
        return started

    def _report_progress(self, current: int, total: int, name: str) -> None:
        """Chamado pela thread de trabalho; redireciona a atualização para a thread da UI."""
        self._tasks.post(lambda: self.panel.update_progress(current, total, name))

    def _cancel(self) -> None:
        self._cancel_event.set()
        self.panel.mark_cancelling()

    def _finish(self, report: BatchReport, job: BatchJob, title: str) -> None:
        self.panel.hide()
        if report.needs_restore_point_consent:
            self._ask_to_continue_without_restore_point(report, job, title)
            return
        if report.restart_required:
            self._on_restart_needed(report.restart_required)
        BatchReportDialog(self._view, title, report, on_restart=self._on_request_restart)

    def _ask_to_continue_without_restore_point(self, report: BatchReport, job: BatchJob, title: str) -> None:
        reason = report.restore_point.error if report.restore_point else "motivo desconhecido."
        ConfirmDialog(
            self._view,
            _NO_RESTORE_POINT_TITLE,
            _NO_RESTORE_POINT_MESSAGE.format(reason=reason),
            [],
            "Continuar sem ponto",
            lambda: self.start(job, title, "Iniciando...", allow_without_restore_point=True),
        )

    def _fail(self, exc: Exception) -> None:
        self.panel.hide()
        InfoDialog(self._view, "Erro inesperado", f"A operação foi interrompida: {exc}")
