from django.db import migrations


def populate_weekly_routine(apps, schema_editor):
    RoutineSlot = apps.get_model('academics', 'RoutineSlot')
    WeeklyRoutine = apps.get_model('academics', 'WeeklyRoutine')

    term_routines = {}

    for slot in RoutineSlot.objects.select_related('course_offering__academic_term').all():
        term_id = slot.course_offering.academic_term_id

        if term_id not in term_routines:
            routine, _ = WeeklyRoutine.objects.get_or_create(
                academic_term_id=term_id,
                defaults={'name': f"{slot.course_offering.academic_term.name} Routine"},
            )
            term_routines[term_id] = routine

        slot.weekly_routine = term_routines[term_id]
        slot.save(update_fields=['weekly_routine'])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0009_weeklyroutine_routineslot'),
    ]

    operations = [
        migrations.RunPython(populate_weekly_routine, noop_reverse),
    ]
