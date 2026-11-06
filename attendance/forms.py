# attendance/forms.py
from django import forms
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from profiles.models import UserProfile

from .models import Leave
from .services import deadline_passed, informed_on_range

# Format hint shown in the date fields. It is a data attribute because
# "placeholder" is not valid on type="date" inputs; the flatpickr init
# scripts copy it to the visible input (onReady).
DATE_PLACEHOLDER = _("TT.MM.JJJJ")

# <input type="date"> and flatpickr (dateFormat "Y-m-d") both need ISO
# values; Django would otherwise render the locale format (dd.mm.yyyy).
ISO_DATE = "%Y-%m-%d"


class LeaveRequestForm(forms.ModelForm):
    class Meta:
        model = Leave
        fields = [
            "category",
            "date_start",
            "date_end",
            "leave_type",
        ]
        labels = {
            "category": _("Kategorie"),
            "date_start": _("Startdatum"),
            "date_end": _("Enddatum"),
            "leave_type": _("Art"),
        }
        widgets = {
            "date_start": forms.DateInput(
                format=ISO_DATE,
                attrs={"type": "date", "class": "datepicker",
                       "data-placeholder": DATE_PLACEHOLDER}
            ),
            "date_end": forms.DateInput(
                format=ISO_DATE,
                attrs={"type": "date", "class": "datepicker",
                       "data-placeholder": DATE_PLACEHOLDER}
            ),
            "category": forms.Select(
                attrs={"class": "category"}
            ),
            "leave_type": forms.Select(
                attrs={"class": "leave_type"}
            ),
        }


class LeaveSummaryForm(forms.Form):
    category = forms.ChoiceField(
        choices=[('', '---------')] + Leave.Category.choices,
        required=False,
        label=_("Kategorie"),
        widget=forms.Select(attrs={"class": "category"})
    )
    leave_type = forms.ChoiceField(
        choices=[('', '---------')] + Leave.LeaveType.choices,
        required=False,
        label=_("Art"),
        widget=forms.Select(attrs={"class": "leave_type"})
    )
    status = forms.ChoiceField(
        choices=[('', '---------')] + Leave.Status.choices,
        required=False,
        label=_("Status"),
        widget=forms.Select(attrs={"class": "status"})
    )
    date_start = forms.DateField(
        required=False,
        label=_("Startdatum"),
        widget=forms.DateInput(
            format=ISO_DATE,
            attrs={"type": "date", "class": "datepicker",
                   "data-placeholder": DATE_PLACEHOLDER}
        )
    )
    date_end = forms.DateField(
        required=False,
        label=_("Enddatum"),
        widget=forms.DateInput(
            format=ISO_DATE,
            attrs={"type": "date", "class": "datepicker",
                   "data-placeholder": DATE_PLACEHOLDER}
        )
    )


class EmployeeLeaveRequestUpdateForm(forms.ModelForm):
    # The request as the approver saw it (Leave.snapshot()). The view
    # compares it with the saved request before deciding.
    snapshot = forms.CharField(widget=forms.HiddenInput, required=False)

    class Meta:
        model = Leave
        fields = ("status",)
        widgets = {
            "status": forms.Select(attrs={"class": "status"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = [
            (Leave.Status.APPROVED, _("Genehmigt")),
            (Leave.Status.DENIED, _("Abgelehnt")),
        ]
        self.fields["snapshot"].initial = self.instance.snapshot()


class LeaveExpiryNoticeForm(forms.Form):
    """
    The owner or an admin confirms that the selected employees were
    warned that their leave expires on notice_deadline: carried-over
    leave on 31 March (notice in Q1), the leave left on 31 December
    (notice in Q2-Q4). informed_on must lie in that period
    (services.informed_on_range).

    employees: the employees who may be selected, i.e. those the user may
    confirm for and who have no active confirmation for the deadline yet
    (services.unconfirmed_expiry_notice_profiles). Anybody else sent in
    the form is rejected.

    deadline: the deadline the page was shown for. Only the current one
    (notice_deadline) is accepted, so a page left open past the deadline
    cannot confirm a notice for the deadline that has passed, nor for
    the next one by mistake.
    """
    deadline = forms.DateField(widget=forms.HiddenInput)
    employees = forms.ModelMultipleChoiceField(
        queryset=UserProfile.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        error_messages={
            "required": _("Bitte wählen Sie mindestens einen Mitarbeiter "
                          "aus."),
            "invalid_choice": _("Bitte wählen Sie nur Mitarbeiter aus der "
                                "Liste aus."),
        },
    )
    informed_on = forms.DateField(
        label=_("Hingewiesen am"),
        widget=forms.DateInput(
            format=ISO_DATE,
            attrs={"type": "date", "class": "form-control datepicker",
                   "data-placeholder": DATE_PLACEHOLDER},
        ),
    )

    def __init__(self, *args, employees, notice_deadline, today,
                 **kwargs):
        super().__init__(*args, **kwargs)
        self.notice_deadline = notice_deadline
        self.today = today
        self.earliest, self.latest = informed_on_range(
            notice_deadline, today)

        self.fields["employees"].queryset = employees
        informed_on = self.fields["informed_on"]
        informed_on.initial = self.latest
        informed_on.widget.attrs.update({
            "min": self.earliest.isoformat(),
            "max": self.latest.isoformat(),
        })

    def clean_deadline(self):
        posted = self.cleaned_data["deadline"]
        if posted == self.notice_deadline:
            return posted
        if deadline_passed(posted, self.today):
            raise forms.ValidationError(
                _("Der Verfall am %(deadline)s ist vorbei. Der Status kann "
                  "nicht mehr geändert werden.")
                % {"deadline": date_format(posted, "d.m.Y")})
        raise forms.ValidationError(
            _("Hinweise können nur für den Verfall am %(deadline)s "
              "bestätigt werden.")
            % {"deadline": date_format(self.notice_deadline, "d.m.Y")})

    def clean_informed_on(self):
        informed_on = self.cleaned_data["informed_on"]
        if informed_on > self.today:
            raise forms.ValidationError(
                _("Das Datum darf nicht in der Zukunft liegen."))
        if informed_on > self.notice_deadline:
            raise forms.ValidationError(
                _("Der Hinweis muss spätestens am %(deadline)s gegeben "
                  "worden sein.")
                % {"deadline": date_format(
                    self.notice_deadline, "d.m.Y")})
        if informed_on < self.earliest:
            raise forms.ValidationError(
                _("Für den Verfall am %(deadline)s zählt ein Hinweis ab "
                  "dem %(earliest)s.")
                % {"deadline": date_format(
                    self.notice_deadline, "d.m.Y"),
                   "earliest": date_format(self.earliest, "d.m.Y")})
        return informed_on
