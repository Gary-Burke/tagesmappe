# business/export.py
"""
Self-service data export (Data Act / provider switching).

CATEGORIES is the single source of truth: it drives the CSV files,
data.json, schema.json and the public schema page (pages.views.data_schema).
Change a field here and the export and the published schema change together.
Bump SCHEMA_VERSION whenever a field is added, removed or renamed.
"""
import csv
import io
import json
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Callable

from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _

from attendance.models import (
    EmployeeLeaveYear,
    Leave,
    LeaveExpiryNotice,
    WorkingHours,
)
from legal.models import ConsentRecord
from profiles.models import (
    Account,
    Invitation,
    SubdivisionHistory,
    UserProfile,
    WorkWeekendsHistory,
)

from .models import BusinessDetails

SCHEMA_VERSION = "1.3"

CSV_DELIMITER = ";"  # German Excel opens this directly
# Cells starting with these characters can be run as formulas by Excel.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class Field:
    name: str          # column / JSON key as published
    type: str          # integer, text, boolean, date, datetime, time, decimal
    description: object  # lazy translated string
    attr: str = ""     # attribute path on the model; defaults to name

    @property
    def path(self):
        return self.attr or self.name


@dataclass(frozen=True)
class Category:
    key: str           # file name without extension
    description: object
    queryset: Callable  # account -> queryset, always scoped to the account
    fields: tuple


CATEGORIES = (
    Category(
        key="profiles",
        description=_("Nutzerprofile des Kontos (Inhaber und Mitarbeiter, "
                      "auch deaktivierte). Passwörter sind nicht enthalten."),
        queryset=lambda account: UserProfile.objects.filter(
            account=account).select_related("user").order_by("id"),
        fields=(
            Field("id", "integer", _("Kennung des Profils")),
            Field("email", "text", _("E-Mail-Adresse"), "user.email"),
            Field("first_name", "text", _("Vorname")),
            Field("last_name", "text", _("Nachname")),
            Field("role", "text", _("Rolle: owner (Inhaber), admin (Admin) "
                                    "oder staff (Mitarbeiter)")),
            Field("preferred_language", "text", _("Spracheinstellung "
                                                  "(de oder en)")),
            Field("subdivision", "text", _("Arbeitsort (Bundesland-Kürzel)")),
            Field("work_weekends", "boolean", _("Arbeitet am Wochenende")),
            Field("is_active", "boolean", _("Profil ist aktiv "
                                            "(false = entfernt)")),
            Field("initial_leave_days", "decimal", _("Urlaubsansatz im "
                                                     "Eintrittsjahr (Tage)")),
            Field("annual_leave_days", "decimal", _("Jährlicher "
                                                    "Urlaubsanspruch (Tage)")),
            Field("created_at", "datetime", _("Zeitpunkt der Erstellung")),
        ),
    ),
    Category(
        key="working_hours",
        description=_("Erfasste Arbeitszeiten."),
        queryset=lambda account: WorkingHours.objects.filter(
            user_profile__account=account).order_by("workday", "id"),
        fields=(
            Field("profile_id", "integer", _("Kennung des Profils "
                                             "(siehe profiles)"),
                  "user_profile_id"),
            Field("workday", "date", _("Arbeitstag")),
            Field("time_arrived", "time", _("Arbeitsbeginn (HH:MM)")),
            Field("time_departed", "time", _("Arbeitsende (HH:MM)")),
            Field("lunch_duration_minutes", "integer",
                  _("Pausendauer in Minuten")),
            Field("locked", "boolean", _("Eintrag gesperrt: Monat vorbei, "
                                         "Beginn und Ende erfasst")),
            Field("created_at", "datetime", _("Zeitpunkt der Erstellung")),
        ),
    ),
    Category(
        key="leave",
        description=_("Abwesenheiten: Jahresurlaub, Krankmeldung, "
                      "Kindkrankmeldung, Elternzeit und Sonderurlaub. "
                      "Summen je Kategorie werden nicht berechnet; Salden "
                      "gibt es nur für den Jahresurlaub (siehe "
                      "leave_year_balances)."),
        queryset=lambda account: Leave.objects.filter(
            user_profile__account=account).order_by("id"),
        fields=(
            Field("id", "integer", _("Kennung der Abwesenheit")),
            Field("profile_id", "integer", _("Kennung des Profils "
                                             "(siehe profiles)"),
                  "user_profile_id"),
            Field("category", "text", _("Kategorie: annual, sick, child, "
                                        "parental oder special")),
            Field("date_start", "date", _("Erster Tag")),
            Field("date_end", "date", _("Letzter Tag")),
            Field("leave_type", "text", _("full_day (ganztägig) oder "
                                          "half_day (halbtägig)")),
            Field("status", "text", _("Status: pending, approved, denied, "
                                      "completed oder withdrawn")),
            Field("approved_by_profile_id", "integer",
                  _("Kennung des entscheidenden Profils"), "approved_by_id"),
            Field("approved_at", "datetime", _("Zeitpunkt der Entscheidung")),
            Field("created_at", "datetime", _("Zeitpunkt der Erstellung")),
        ),
    ),
    Category(
        key="leave_year_balances",
        description=_("Berechnete Urlaubssalden pro Profil und Jahr (Tage)."),
        queryset=lambda account: EmployeeLeaveYear.objects.filter(
            user_profile__account=account).order_by("year", "id"),
        fields=(
            Field("profile_id", "integer", _("Kennung des Profils "
                                             "(siehe profiles)"),
                  "user_profile_id"),
            Field("year", "integer", _("Jahr")),
            Field("entitlement_days", "decimal", _("Urlaubsanspruch")),
            Field("carried_over_days", "decimal", _("Übertrag aus dem "
                                                    "Vorjahr")),
            Field("carryover_used_days", "decimal", _("Genommener "
                                                      "Resturlaub")),
            Field("carryover_expired_days", "decimal",
                  _("Verfallener Resturlaub (nur mit bestätigtem Hinweis, "
                    "siehe leave_expiry_notices)")),
            Field("year_end_expired_days", "decimal",
                  _("Am Jahresende verfallener Urlaub (nur mit bestätigtem "
                    "Hinweis, siehe leave_expiry_notices)")),
            Field("annual_leave_taken_days", "decimal",
                  _("Genommener Jahresurlaub gesamt")),
            Field("current_year_used_days", "decimal",
                  _("Genommener Urlaub aus dem laufenden Jahr")),
            Field("remaining_days", "decimal", _("Verbleibender Urlaub")),
            Field("calculated_at", "datetime", _("Zeitpunkt der "
                                                 "Berechnung")),
        ),
    ),
    Category(
        key="leave_expiry_notices",
        description=_("Bestätigungen des Inhabers oder eines Admins, dass "
                      "ein Mitarbeiter auf den Verfall seines Urlaubs "
                      "hingewiesen wurde, auch zurückgenommene: zum "
                      "31. März für übertragenen Resturlaub, zum "
                      "31. Dezember für den Jahresurlaub. Ohne gültige "
                      "Bestätigung verfällt der Urlaub in Tagesmappe "
                      "nicht."),
        queryset=lambda account: LeaveExpiryNotice.objects.filter(
            user_profile__account=account).order_by("id"),
        fields=(
            Field("profile_id", "integer", _("Kennung des Profils "
                                             "(siehe profiles)"),
                  "user_profile_id"),
            Field("deadline", "date", _("Verfall: 31. März (übertragener "
                                        "Resturlaub) oder 31. Dezember "
                                        "(Jahresurlaub)")),
            Field("informed_on", "date", _("Tag des Hinweises an den "
                                           "Mitarbeiter")),
            Field("confirmed_by_profile_id", "integer",
                  _("Kennung des bestätigenden Profils"), "confirmed_by_id"),
            Field("confirmed_at", "datetime", _("Zeitpunkt der "
                                                "Bestätigung")),
            Field("withdrawn_by_profile_id", "integer",
                  _("Kennung des Profils, das die Bestätigung "
                    "zurückgenommen hat"), "withdrawn_by_id"),
            Field("withdrawn_at", "datetime", _("Zeitpunkt der Rücknahme "
                                                "(leer = gültig)")),
        ),
    ),
    Category(
        key="business_details",
        description=_("Unternehmensdaten."),
        queryset=lambda account: BusinessDetails.objects.filter(
            account=account),
        fields=(
            Field("name", "text", _("Name des Unternehmens")),
            Field("local_tax_id", "text", _("Steuernummer / USt-IdNr.")),
            Field("country", "text", _("Land (ISO-Code)"), "country.code"),
        ),
    ),
    Category(
        key="account",
        description=_("Kontostatus und Abonnement (ohne Zahlungsdaten und "
                      "Rechnungen)."),
        queryset=lambda account: Account.objects.filter(
            pk=account.pk).select_related("subscription_plan"),
        fields=(
            Field("account_status", "text", _("Status: trial, active, grace, "
                                              "cancelled oder locked")),
            Field("subscription_plan", "text", _("Plan-Schlüssel"),
                  "subscription_plan.plan_key"),
            Field("trial_start_date", "datetime", _("Beginn der Testphase")),
            Field("trial_end_date", "datetime", _("Ende der Testphase")),
            Field("subscription_start_date", "datetime",
                  _("Beginn des Abonnements")),
            Field("current_period_end", "datetime",
                  _("Ende des aktuellen Abrechnungszeitraums")),
            Field("locked_at", "datetime", _("Zeitpunkt der Sperrung")),
            Field("created_at", "datetime", _("Zeitpunkt der Erstellung")),
        ),
    ),
    Category(
        key="invitations",
        description=_("Einladungen an Mitarbeiter (ohne Einladungslink)."),
        queryset=lambda account: Invitation.objects.filter(
            account=account).order_by("id"),
        fields=(
            Field("email", "text", _("E-Mail-Adresse der eingeladenen "
                                     "Person")),
            Field("status", "text", _("Status: pending, accepted, expired "
                                      "oder revoked")),
            Field("invited_by_profile_id", "integer",
                  _("Kennung des einladenden Profils"), "invited_by_id"),
            Field("expires_at", "datetime", _("Gültig bis")),
            Field("created_at", "datetime", _("Zeitpunkt der Erstellung")),
        ),
    ),
    Category(
        key="subdivision_history",
        description=_("Verlauf des Arbeitsorts (Bundesland) pro Profil."),
        queryset=lambda account: SubdivisionHistory.objects.filter(
            user_profile__account=account).order_by("id"),
        fields=(
            Field("profile_id", "integer", _("Kennung des Profils "
                                             "(siehe profiles)"),
                  "user_profile_id"),
            Field("subdivision", "text", _("Bundesland-Kürzel")),
            Field("effective_from", "date", _("Gültig ab")),
        ),
    ),
    Category(
        key="work_weekends_history",
        description=_("Verlauf der Einstellung zur Wochenendarbeit "
                      "pro Profil."),
        queryset=lambda account: WorkWeekendsHistory.objects.filter(
            user_profile__account=account).order_by("id"),
        fields=(
            Field("profile_id", "integer", _("Kennung des Profils "
                                             "(siehe profiles)"),
                  "user_profile_id"),
            Field("work_weekends", "boolean", _("Arbeitet am Wochenende")),
            Field("effective_from", "date", _("Gültig ab")),
        ),
    ),
    Category(
        key="consent_records",
        description=_("Nachweise erteilter Zustimmungen (ohne IP-Adresse "
                      "und Browserkennung)."),
        queryset=lambda account: ConsentRecord.objects.filter(
            user_profile__account=account).order_by("id"),
        fields=(
            Field("profile_id", "integer", _("Kennung des Profils "
                                             "(siehe profiles)"),
                  "user_profile_id"),
            Field("document_type", "text", _("Dokumentart")),
            Field("document_hash", "text", _("Prüfsumme (SHA-256) des "
                                             "akzeptierten Textes")),
            Field("consented_at", "datetime", _("Zeitpunkt der Zustimmung")),
        ),
    ),
)


def get_schema():
    """
    Plain-data version of CATEGORIES (strings resolved in the active
    language). Used by the schema page and by schema.json.
    """
    return [
        {
            "key": category.key,
            "filename": f"{category.key}.csv",
            "description": str(category.description),
            "fields": [
                {
                    "name": field.name,
                    "type": field.type,
                    "description": str(field.description),
                }
                for field in category.fields
            ],
        }
        for category in CATEGORIES
    ]


def _get(obj, path):
    """
    Follows a dotted attribute path; returns None if a value on the way is
    None. A misspelled attribute raises AttributeError on purpose, so it
    cannot silently produce an empty column.
    """
    for part in path.split("."):
        obj = getattr(obj, part)
        if obj is None:
            return None
    return obj


def to_plain(value):
    """Converts a model value to what is written to CSV/JSON."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, datetime):  # before date: datetime is a date
        return timezone.localtime(value).isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value)


def _csv_cell(raw):
    # Only real text is prefixed; numbers such as -2 must stay numbers.
    if isinstance(raw, str) and raw.startswith(FORMULA_PREFIXES):
        return "'" + raw
    plain = to_plain(raw)
    if plain is None:
        return ""
    if isinstance(plain, bool):
        return "true" if plain else "false"
    return plain


def _csv_bytes(category, raw_rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=CSV_DELIMITER, lineterminator="\r\n")
    writer.writerow([field.name for field in category.fields])
    for raw_row in raw_rows:
        writer.writerow([_csv_cell(raw) for raw in raw_row])
    return buffer.getvalue().encode("utf-8-sig")  # BOM for Excel


def _readme(exported_at):
    return (
        "Tagesmappe - Datenexport / Data export\r\n"
        f"Exportiert am / Exported at: {exported_at}\r\n"
        f"Schema-Version: {SCHEMA_VERSION}\r\n"
        "\r\n"
        "Inhalt / Contents\r\n"
        "- *.csv: eine Datei pro Datenkategorie / one file per category\r\n"
        "- data.json: alle Kategorien in einer Datei / all categories\r\n"
        "- schema.json: Beschreibung aller Felder / field descriptions\r\n"
        "\r\n"
        "Format\r\n"
        f"- CSV: UTF-8 mit BOM, Trennzeichen '{CSV_DELIMITER}'\r\n"
        "- Datum/Date: YYYY-MM-DD; Zeit/Time: HH:MM; "
        "Zeitstempel/Timestamp: ISO 8601 (Europe/Berlin)\r\n"
        "- Textzellen, die mit = + - @ beginnen, haben ein vorangestelltes "
        "' (Schutz vor Formeln in Tabellenkalkulationen) / Text cells "
        "starting with = + - @ are prefixed with ' (spreadsheet formula "
        "protection)\r\n"
        "- Boolesche Werte/Booleans: true/false\r\n"
        "- Leere Zelle / empty cell = kein Wert / no value\r\n"
    )


def build_export_zip(account):
    """Returns the ZIP file (bytes) with all data of the given account."""
    # Always German so the published schema text is stable.
    with translation.override("de"):
        exported_at = to_plain(timezone.now())
        schema = get_schema()
        data = {}
        buffer = io.BytesIO()

        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.txt", _readme(exported_at))

            for category in CATEGORIES:
                names = [field.name for field in category.fields]
                raw_rows = [
                    [_get(obj, field.path) for field in category.fields]
                    for obj in category.queryset(account)
                ]
                archive.writestr(
                    f"{category.key}.csv", _csv_bytes(category, raw_rows))
                data[category.key] = [
                    dict(zip(names, (to_plain(raw) for raw in raw_row)))
                    for raw_row in raw_rows
                ]

            archive.writestr("data.json", json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "exported_at": exported_at,
                    "data": data,
                },
                ensure_ascii=False, indent=2,
            ))
            archive.writestr("schema.json", json.dumps(
                {"schema_version": SCHEMA_VERSION, "files": schema},
                ensure_ascii=False, indent=2,
            ))

    return buffer.getvalue()
