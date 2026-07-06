import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0010_populate_weekly_routine'),
    ]

    operations = [
        migrations.AlterField(
            model_name='routineslot',
            name='weekly_routine',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='slots', to='academics.weeklyroutine'),
        ),
        migrations.AlterUniqueTogether(
            name='routineslot',
            unique_together={('weekly_routine', 'course_offering', 'weekday', 'start_time')},
        ),
    ]
