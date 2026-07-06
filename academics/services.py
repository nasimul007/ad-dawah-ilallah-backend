from datetime import timedelta

from django.db import transaction
from rest_framework import serializers

from academics.models import AcademicTerm, ClassSession, RoutineSlot


class AcademicTermService:

    @staticmethod
    @transaction.atomic
    def set_current_term(term: AcademicTerm):
        AcademicTerm.objects.filter(
            institution=term.institution,
            is_current=True
        ).exclude(id=term.id).update(is_current=False)

        term.is_current = True
        term.save(update_fields=["is_current"])


class RoutineSessionGenerator:
    """Generates dated `ClassSession` rows from `RoutineSlot` recurrences."""

    @staticmethod
    def _weekday_for(a_date):
        # Python: Monday=0 .. Sunday=6 -> project convention: Sunday=0 .. Saturday=6
        return (a_date.weekday() + 1) % 7

    @classmethod
    @transaction.atomic
    def generate_for_routine(
        cls,
        weekly_routine,
        start_date=None,
        end_date=None,
        slot_ids=None,
        course_offering_ids=None,
        weekdays=None,
        overwrite=False,
    ):
        term = weekly_routine.academic_term
        start_date = start_date or term.start_date
        end_date = end_date or term.end_date

        if not start_date or not end_date:
            raise serializers.ValidationError(
                "start_date/end_date are required (academic term has no dates set)."
            )
        if start_date > end_date:
            raise serializers.ValidationError(
                "End date must be after start date."
            )

        slots = weekly_routine.slots.select_related(
            "course_offering", "course_offering__course"
        )
        if slot_ids:
            slots = slots.filter(id__in=slot_ids)
        if course_offering_ids:
            slots = slots.filter(course_offering_id__in=course_offering_ids)
        if weekdays:
            slots = slots.filter(weekday__in=weekdays)

        slots = list(slots)
        return cls._generate_from_slots(slots, start_date, end_date, overwrite)

    @classmethod
    @transaction.atomic
    def generate_for_slot(cls, slot: RoutineSlot, start_date=None, end_date=None, overwrite=False):
        term = slot.weekly_routine.academic_term
        start_date = start_date or term.start_date
        end_date = end_date or term.end_date

        if not start_date or not end_date:
            raise serializers.ValidationError(
                "start_date/end_date are required (academic term has no dates set)."
            )
        if start_date > end_date:
            raise serializers.ValidationError(
                "End date must be after start date."
            )

        return cls._generate_from_slots([slot], start_date, end_date, overwrite)

    @classmethod
    def _generate_from_slots(cls, slots, start_date, end_date, overwrite):
        created = []
        updated = []
        skipped = []

        slots_by_weekday = {}
        for slot in slots:
            slots_by_weekday.setdefault(slot.weekday, []).append(slot)

        if not slots_by_weekday:
            return {"created": [], "updated": [], "skipped": []}

        current = start_date
        while current <= end_date:
            day_weekday = cls._weekday_for(current)
            for slot in slots_by_weekday.get(day_weekday, []):
                existing = ClassSession.objects.filter(
                    course_offering=slot.course_offering,
                    session_date=current,
                ).first()

                if existing:
                    if overwrite and (existing.routine_slot_id is None or existing.routine_slot_id == slot.id):
                        existing.routine_slot = slot
                        existing.start_time = slot.start_time
                        existing.end_time = slot.end_time
                        existing.class_type = slot.class_type
                        existing.save(update_fields=[
                            "routine_slot", "start_time", "end_time", "class_type"
                        ])
                        updated.append(existing)
                    else:
                        skipped.append(existing)
                    continue

                session = ClassSession.objects.create(
                    course_offering=slot.course_offering,
                    routine_slot=slot,
                    session_date=current,
                    start_time=slot.start_time,
                    end_time=slot.end_time,
                    class_type=slot.class_type,
                )
                created.append(session)

            current += timedelta(days=1)

        return {"created": created, "updated": updated, "skipped": skipped}
