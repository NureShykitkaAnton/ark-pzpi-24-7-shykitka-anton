"""CLI-команда початкового відновлення бази даних EnergyMonitor із JSON-файлу резервної копії.

Призначена для сценарію disaster recovery (відновлення на повністю порожній БД після
повторного розгортання та застосування міграцій Alembic), коли у БД ще немає ні
авторизованого адміністратора, ні запису SystemBackup.

Використання:
    uv run python -m app.cli.restore_backup --file backups/energymon_backup_*.dump.json
    uv run python -m app.cli.restore_backup --file backup.dump.json --sha256 <hex> --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_maker
from app.modules.admin.repository import AuditLogRepository, SystemBackupRepository
from app.modules.admin.service import AdminService
from app.modules.budgets.repository import BudgetRepository
from app.modules.lines.repository import PowerLineRepository
from app.modules.tariffs.repository import TariffRepository
from app.modules.telemetry.repository import TelemetryRepository


def build_admin_service(session: AsyncSession) -> AdminService:
    """Ініціалізує AdminService для автономного CLI-відновлення без HTTP-контексту."""
    return AdminService(
        session=session,
        audit_repo=AuditLogRepository(session),
        backup_repo=SystemBackupRepository(session),
        tariff_repo=TariffRepository(session),
        line_repo=PowerLineRepository(session),
        budget_repo=BudgetRepository(session),
        telemetry_repo=TelemetryRepository(session),
    )


async def restore_database_from_file(
    file_path: Path,
    expected_sha256: str | None = None,
    dry_run: bool = False,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Виконує початкове відновлення БД із JSON-файлу резервної копії."""
    if session is not None:
        service = build_admin_service(session)
        return await service.restore_from_file(
            file_path=file_path, expected_sha256=expected_sha256, dry_run=dry_run
        )

    async with async_session_maker() as owned_session:
        try:
            service = build_admin_service(owned_session)
            result = await service.restore_from_file(
                file_path=file_path, expected_sha256=expected_sha256, dry_run=dry_run
            )
            await owned_session.commit()
            return result
        except Exception:
            await owned_session.rollback()
            raise


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.restore_backup",
        description="Початкове відновлення БД EnergyMonitor із JSON-файлу резервної копії.",
    )
    parser.add_argument(
        "--file",
        required=True,
        type=Path,
        help="Шлях до JSON-файлу резервної копії (*.dump.json).",
    )
    parser.add_argument(
        "--sha256",
        default=None,
        help="Очікувана контрольна сума SHA-256 файлу резервної копії (опціонально).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Лише перевірити цілісність файлу без внесення змін у БД.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = asyncio.run(
        restore_database_from_file(
            file_path=args.file,
            expected_sha256=args.sha256,
            dry_run=args.dry_run,
        )
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
