from django.contrib import admin
from .models import EmployeeLeaveYear, WorkingHours, Leave

# Register your models here.


admin.site.register(WorkingHours)
admin.site.register(Leave)
admin.site.register(EmployeeLeaveYear)
