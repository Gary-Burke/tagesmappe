# Generated manually. Do not run migrations from this change set yet.

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0007_alter_leave_status'),
        ('profiles', '0010_userprofile_annual_leave_days_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='EmployeeLeaveYear',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('year', models.PositiveIntegerField()),
                ('entitlement_days', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('carried_over_days', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('carryover_used_days', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('carryover_expired_days', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('annual_leave_taken_days', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('current_year_used_days', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('remaining_days', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('calculated_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user_profile', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='leave_years', to='profiles.userprofile')),
            ],
            options={
                'verbose_name': 'Employee leave year',
                'verbose_name_plural': 'Employee leave years',
                'ordering': ['-year', 'user_profile__first_name', 'user_profile__last_name'],
                'unique_together': {('user_profile', 'year')},
            },
        ),
    ]
