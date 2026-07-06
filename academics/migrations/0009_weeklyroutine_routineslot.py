import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0008_course_class_routine_text_course_outline_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='WeeklyRoutine',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(blank=True, max_length=150, null=True)),
                ('is_published', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('academic_term', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='weekly_routine', to='academics.academicterm')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('updated_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'weekly_routines',
                'ordering': ['-academic_term__start_date'],
            },
        ),
        migrations.RenameModel(
            old_name='ClassRoutine',
            new_name='RoutineSlot',
        ),
        migrations.AlterModelTable(
            name='routineslot',
            table='routine_slots',
        ),
        migrations.AlterModelOptions(
            name='routineslot',
            options={'ordering': ['weekday', 'start_time']},
        ),
        migrations.AlterUniqueTogether(
            name='routineslot',
            unique_together=set(),
        ),
        migrations.AddField(
            model_name='routineslot',
            name='weekly_routine',
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name='slots', to='academics.weeklyroutine'),
        ),
        migrations.AlterField(
            model_name='routineslot',
            name='course_offering',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='routine_slots', to='academics.courseoffering'),
        ),
        migrations.AddField(
            model_name='classsession',
            name='routine_slot',
            field=models.ForeignKey(blank=True, help_text='Routine slot this session was auto-generated from, if any.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='generated_sessions', to='academics.routineslot'),
        ),
    ]
