"""Project committed, detached timer plans onto the PWA wire format."""

from collections import Counter
from dataclasses import replace
from datetime import date, datetime

from PySide6.QtCore import QCoreApplication, QDate, QDateTime, QLocale

from solin.core.clock_text import clock_text
from solin.core.remote_control.features import TimerRemoteFeatureFlags
from solin.core.remote_control.sanitization import public_subtitle, public_title
from solin.core.remote_control.timer.contracts import (
    CustomSchedulePartWireItem,
    CustomScheduleSectionWireItem,
    CustomScheduleWireItem,
    PacingTransitionsWireSnapshot,
    TimerClockWireConfig,
    TimerControlCapabilities,
    TimerLiveWireSnapshot,
    TimerPacingWireSnapshot,
    TimerPartWireItem,
    TimerScheduleWireSnapshot,
)

from ..timer.models import (
    CONFIGURABLE_PART_SECTIONS,
    CustomSectionIcon,
    PartKind,
    PartState,
    Section,
    TimerSnapshot,
)
from ..timer.part_titles import CBS_TITLE
from ..timer.report_data import duration
from ..timer.snapshots import CustomScheduleSnapshot, Group, Part, Plan
from ..timer.titles import part_title, section_title


def _local_utc_offset_minutes(epoch_seconds: float) -> int:
    local_dt = datetime.fromtimestamp(epoch_seconds).astimezone()
    offset = local_dt.utcoffset()
    return int(round(offset.total_seconds() / 60.0)) if offset is not None else 0


def live_snapshot(
    plan: Plan, snap: TimerSnapshot, schedule: TimerScheduleWireSnapshot
) -> TimerLiveWireSnapshot:
    wire_config = TimerClockWireConfig.from_clock_config(plan.clock)
    epoch_seconds = float(snap.wall_clock_epoch)
    server_epoch_ms = max(0, int(round(epoch_seconds * 1000.0)))
    utc_offset = _local_utc_offset_minutes(epoch_seconds)
    if not snap.active or snap.active_part_id is None:
        return TimerLiveWireSnapshot.idle(
            server_epoch_ms=server_epoch_ms,
            utc_offset_minutes=utc_offset,
            clock_config=wire_config,
        )

    title = next(item.title for item in schedule.parts if item.id == snap.active_part_id)
    active_section = snap.active_section
    if isinstance(active_section, str) and not isinstance(active_section, Section):
        active_section = public_subtitle(active_section) or None

    return TimerLiveWireSnapshot(
        live_revision=0,
        server_epoch_ms=server_epoch_ms,
        utc_offset_minutes=utc_offset,
        active=True,
        state=snap.state,
        direction=snap.direction,
        active_part_id=snap.active_part_id,
        active_part_title=title,
        active_section=active_section,
        planned_seconds=max(0, int(snap.planned_seconds)),
        elapsed_seconds=max(0.0, float(snap.elapsed_seconds)),
        clock_config=wire_config,
        max_added_elapsed_seconds=snap.max_added_elapsed_seconds,
    )


def _section_icon(group: Group) -> str:
    match group.icon:
        case CustomSectionIcon.DEFAULT:
            return "section_group"
        case CustomSectionIcon.NONE:
            return ""
        case _:
            return group.icon.value


def _parts(plan: Plan, locale: QLocale) -> tuple[TimerPartWireItem, ...]:
    groups = {entry.id: entry for entry in plan.entries if isinstance(entry, Group)}
    totals: Counter[str] = Counter()
    counts: Counter[str] = Counter()
    running = False
    for part in plan.parts():
        key = part.section_id or ""
        totals[key] += part.planned_seconds
        if (
            plan.custom
            or key != Section.LIVING
            or (part.kind is not PartKind.CBS and part.canonical_title != CBS_TITLE)
        ):
            counts[key] += 1
        running |= part.state is PartState.RUNNING

    items = []
    positions: Counter[str] = Counter()
    number = 0
    for index, part in enumerate(plan.parts(), 1):
        key = part.section_id or ""
        positions[key] += 1
        number += int(part.numbered)
        position = positions[key]
        group = groups.get(key)
        section = key if plan.custom else Section(key)
        header = ""
        icon = ""
        if group:
            header = group.title
            icon = _section_icon(group)
        elif not plan.custom and section not in (Section.OPENING_COMMENTS, Section.CONCLUDING_COMMENTS):
            header = section_title(key)
            icon = key
        title = public_title(part_title(part, position), f"Part {index}")
        canonical = title
        if part.customized and not plan.custom:
            source = replace(part, title=part.canonical_title, translatable=True)
            canonical = public_title(part.workbook_title or part_title(source, position), f"Part {index}")

        total = totals[key]
        started = ""
        if part.started_at is not None:
            started = clock_text(locale, QDateTime.fromSecsSinceEpoch(int(part.started_at)).time())
        items.append(
            TimerPartWireItem(
                id=part.id,
                display_number=number if part.numbered else None,
                section=section,
                section_key=key,
                section_icon_key=icon,
                section_header_title=header,
                title=title,
                title_overridden=None if plan.custom else part.customized,
                canonical_title=None if plan.custom else canonical,
                planned_seconds=part.planned_seconds,
                planned_label=duration(part.planned_seconds),
                state=part.state,
                first_of_section=position == 1,
                show_section_header=bool(header),
                configurable_count=isinstance(section, Section) and section in CONFIGURABLE_PART_SECTIONS,
                section_count=counts[key],
                duration_editable=part.state is PartState.IDLE and (not plan.custom or not running),
                section_total_label=(duration(total) if total % 60 else f"{total // 60} min")
                if header
                else "",
                started_label=started,
                result_label=duration(part.accumulated_seconds) if part.state is PartState.STOPPED else "",
                effective_seconds=part.target_seconds if plan.pacing.projection else None,
                adjustment_weight=part.pacing_weight,
            )
        )
    return tuple(items)


def _week_label(week: date, locale: QLocale) -> str:
    monday = QDate(week.year, week.month, week.day)
    sunday = monday.addDays(6)
    first = locale.monthName(monday.month())
    if monday.month() == sunday.month():
        template = QCoreApplication.translate("MeetingDates", "%1 %2–%3")
        values = (first, monday.day(), sunday.day())
    else:
        template = QCoreApplication.translate("MeetingDates", "%1 %2 – %3 %4")
        values = (first, monday.day(), locale.monthName(sunday.month()), sunday.day())
    for index, value in enumerate(values, 1):
        template = template.replace(f"%{index}", str(value))
    return template


def schedule_snapshot(
    plan: Plan, current: date, locale: QLocale, flags: TimerRemoteFeatureFlags
) -> TimerScheduleWireSnapshot:
    items = _parts(plan, locale)
    pacing = plan.pacing
    capabilities = TimerControlCapabilities.from_feature_flags(flags)
    if plan.custom:
        capabilities = replace(
            capabilities,
            can_control_parts=capabilities.can_manage_custom_schedules,
            can_adjust_planned_minutes=capabilities.can_manage_custom_schedules,
            can_set_planned_seconds=(
                capabilities.can_manage_custom_schedules and capabilities.can_set_planned_seconds
            ),
            can_set_section_count=False,
            can_switch_meeting_type=False,
            can_navigate_weeks=False,
        )
    can_export_pdf = bool(items) and (not plan.custom or capabilities.can_manage_custom_schedules)
    return TimerScheduleWireSnapshot(
        schedule_revision=0,
        week_monday=plan.week.isoformat(),
        week_label=_week_label(plan.week, locale),
        is_current_week=not plan.custom and plan.week == current,
        meeting_type=plan.meeting,
        parts=items,
        capabilities=replace(capabilities, can_export_pdf=can_export_pdf),
        pacing=TimerPacingWireSnapshot.from_snapshot(pacing.projection) if pacing.projection else None,
        pacing_mode=pacing.mode,
        pacing_availability=pacing.availability,
        custom_schedule=(
            custom_schedule(CustomScheduleSnapshot(plan.custom, plan.entries, plan.window))
            if plan.custom
            else None
        ),
    )


def custom_schedule(schedule: CustomScheduleSnapshot) -> CustomScheduleWireItem:
    window = schedule.window
    transitions = window.transitions if window else None

    def part_item(part: Part) -> CustomSchedulePartWireItem:
        return CustomSchedulePartWireItem(
            id=part.id,
            title=part.title,
            planned_seconds=part.planned_seconds,
            state=part.state,
            elapsed_seconds=part.accumulated_seconds,
            first_started_epoch=part.started_at,
            started_at_epoch=part.anchor_epoch,
            effective_seconds=part.target_seconds,
            adjustment_weight=part.adjustment_weight,
        )

    entries = tuple(
        CustomScheduleSectionWireItem(
            id=entry.id,
            title=entry.title,
            parts=tuple(part_item(part) for part in entry.parts),
            icon=entry.icon,
            color=entry.color,
        )
        if isinstance(entry, Group)
        else part_item(entry)
        for entry in schedule.entries
    )
    return CustomScheduleWireItem(
        id=schedule.info.id,
        title=schedule.info.title,
        revision=schedule.info.revision,
        entries=entries,
        start_time=window.start_time if window else None,
        end_time=window.end_time if window else None,
        untracked_seconds=window.untracked_seconds if window else None,
        transitions=(
            PacingTransitionsWireSnapshot(tuple(transitions.before_part_seconds), transitions.closing_seconds)
            if transitions is not None
            and (transitions.before_part_seconds or transitions.closing_seconds is not None)
            else None
        ),
    )
