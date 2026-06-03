from django.views.generic.edit import UpdateView
from django.contrib.auth.mixins import LoginRequiredMixin

from .models import BusinessDetails

# Create your views here.


class BusinessDetailUpdateView(UpdateView, LoginRequiredMixin):
    model = BusinessDetails
    fields = ["name", "street_address", "house_number", "postal_code",
              "city", "state", "country", "email", "phone", "tax_number",]
    template_name = "business/business.html"

    def get_form(self, form_class=None):
        form = super().get_form(form_class)

        form.fields["name"].label = "Name der Tagespfleger/Organisation"
        form.fields["street_address"].label = "Anschrift"
        form.fields["house_number"].label = "Hausnummer"
        form.fields["postal_code"].label = "Postleitzahl"
        form.fields["city"].label = "Stadt"
        form.fields["state"].label = "Bundesland"
        form.fields["country"].label = "Land"
        form.fields["email"].label = "Email"
        form.fields["phone"].label = "Telefonnummer"
        form.fields["tax_number"].label = "Steuernummer"

        return form
