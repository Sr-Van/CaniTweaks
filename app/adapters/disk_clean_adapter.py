"""Adaptador de limpeza segura de diretórios, contabilizando o espaço liberado.

A limpeza roda com privilégios de administrador e apaga sem lixeira, então cada destino
passa por várias barreiras antes de ser esvaziado (ver `_is_safe_target`):

1. variáveis de ambiente precisam estar expandidas e o caminho ser absoluto e não-raiz;
2. a própria pasta não pode ser um link simbólico/junção (reparse point);
3. o nome final do caminho já resolvido precisa estar na allowlist de pastas de cache;
4. o caminho resolvido não pode ser, nem conter, uma pasta protegida (perfil, Documentos,
   Windows, Arquivos de Programas...).

Assim, um `%TEMP%` mal configurado (ex.: apontando para Downloads ou para o perfil) é recusado.
"""
import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import FrozenSet, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Nomes de pasta que podem ser esvaziados (comparados sem diferenciar maiúsculas).
DEFAULT_ALLOWED_LEAVES: FrozenSet[str] = frozenset({
    "temp",
    "tmp",
    "prefetch",
    "reportqueue",
    "reportarchive",
    "minidump",
    "d3dscache",
    "dxcache",
    "glcache",
})

# Variáveis de ambiente que apontam para pastas que nunca podem ser esvaziadas nem conter o alvo.
_PROTECTED_ENV_VARS = (
    "USERPROFILE",
    "PUBLIC",
    "OneDrive",
    "OneDriveConsumer",
    "OneDriveCommercial",
    "APPDATA",
    "LOCALAPPDATA",
    "ProgramData",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
    "SystemRoot",
    "windir",
)
_PROTECTED_PROFILE_FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive")

_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


@dataclass(frozen=True)
class CleanSummary:
    """Resumo de uma limpeza: bytes liberados e arquivos que não puderam ser removidos."""

    freed_bytes: int
    failed_files: int


def _normalize(path: Path) -> str:
    """Forma canônica para comparação: caminho real, sem diferenciar maiúsculas no Windows."""
    return os.path.normcase(os.path.realpath(path))


def default_protected_paths() -> List[Path]:
    """Pastas do usuário e do sistema que a limpeza jamais pode atingir."""
    paths = [Path.home()]
    for variable in _PROTECTED_ENV_VARS:
        value = os.environ.get(variable)
        if value:
            paths.append(Path(value))
    system_drive = os.environ.get("SystemDrive")
    if system_drive:
        paths.append(Path(system_drive + "\\"))
    profile = Path(os.environ.get("USERPROFILE") or Path.home())
    paths.extend(profile / folder for folder in _PROTECTED_PROFILE_FOLDERS)
    return paths


class DiskCleanAdapter:
    """Esvazia o conteúdo de diretórios, ignorando arquivos em uso e links simbólicos."""

    def __init__(
        self,
        allowed_leaves: Optional[Iterable[str]] = None,
        protected_paths: Optional[Iterable[Path]] = None,
    ):
        leaves = DEFAULT_ALLOWED_LEAVES if allowed_leaves is None else allowed_leaves
        self._allowed_leaves = frozenset(leaf.casefold() for leaf in leaves)
        self._protected_paths = list(default_protected_paths() if protected_paths is None else protected_paths)

    def clean(self, directories: Iterable[str]) -> CleanSummary:
        freed = failed = 0
        for raw_path in directories:
            path = Path(os.path.expandvars(raw_path))
            if not path.is_dir():
                continue
            reason = self._unsafe_reason(path)
            if reason:
                logger.warning("Diretório ignorado por segurança (%s): %s -> %s", reason, raw_path, path)
                continue
            dir_freed, dir_failed = self._empty_directory(path)
            freed += dir_freed
            failed += dir_failed
        return CleanSummary(freed, failed)

    def is_safe_target(self, path: Path) -> bool:
        """Indica se `path` (já expandido) pode ser esvaziado."""
        return self._unsafe_reason(path) is None

    def _unsafe_reason(self, path: Path) -> Optional[str]:
        """Retorna o motivo da recusa, ou None se o diretório pode ser esvaziado."""
        if "%" in str(path):
            return "variável de ambiente não expandida"
        if not path.is_absolute() or len(path.parts) < 2:
            return "caminho relativo ou raiz de unidade"
        if self._is_reparse_point(path):
            return "a pasta é um link simbólico ou junção"

        resolved = _normalize(path)
        leaf = os.path.basename(resolved).casefold()
        if leaf not in self._allowed_leaves:
            return f"'{os.path.basename(resolved)}' não é uma pasta de cache conhecida"

        for protected in self._protected_paths:
            protected_norm = _normalize(protected)
            if resolved == protected_norm or self._contains(resolved, protected_norm):
                return f"o destino é ou contém uma pasta protegida ({protected})"
        return None

    @staticmethod
    def _contains(ancestor: str, descendant: str) -> bool:
        """True se `descendant` está dentro de `ancestor` (ambos normalizados)."""
        try:
            return os.path.commonpath([ancestor, descendant]) == ancestor and ancestor != descendant
        except ValueError:  # Unidades diferentes.
            return False

    @staticmethod
    def _is_reparse_point(path: Path) -> bool:
        try:
            info = os.lstat(path)
        except OSError:
            return False
        attributes = getattr(info, "st_file_attributes", 0)
        return stat.S_ISLNK(info.st_mode) or bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT)

    def _empty_directory(self, directory: Path) -> Tuple[int, int]:
        """Remove o conteúdo de `directory` (mantendo a própria pasta). Retorna (bytes, falhas)."""
        freed = failed = 0
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return 0, 1

        for entry in entries:
            if self._is_link(entry):
                continue  # Nunca segue nem remove links/junções.
            if entry.is_dir(follow_symlinks=False):
                sub_freed, sub_failed = self._empty_directory(Path(entry.path))
                freed += sub_freed
                failed += sub_failed
                if not self._remove_directory(entry.path):
                    failed += 1
            else:
                size = self._remove_file(entry)
                if size is None:
                    failed += 1
                else:
                    freed += size
        return freed, failed

    @staticmethod
    def _is_link(entry: os.DirEntry) -> bool:
        is_junction = getattr(entry, "is_junction", lambda: False)
        return entry.is_symlink() or is_junction()

    @staticmethod
    def _remove_file(entry: os.DirEntry) -> Optional[int]:
        """Remove um arquivo e retorna seu tamanho, ou None se estiver em uso/protegido."""
        try:
            size = entry.stat(follow_symlinks=False).st_size
            try:
                os.remove(entry.path)
            except PermissionError:
                os.chmod(entry.path, stat.S_IWRITE)  # Arquivo somente leitura.
                os.remove(entry.path)
            return size
        except OSError:
            return None

    @staticmethod
    def _remove_directory(path: str) -> bool:
        try:
            os.rmdir(path)
            return True
        except OSError:
            return False
