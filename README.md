# Tagesmappe

Tagesmappe is a Django-based SaaS web application for small and medium-sized
businesses to manage **employee working hours, leave/vacation, and team
attendance**, with built-in **subscription billing via Stripe** and
**GDPR-conscious account lifecycle management**.

The application is built for the German market (default language `de`,
with `en` support), and is structured as a multi-tenant system: each
business is represented by an **Account**, and every user (owner or staff)
belongs to exactly one Account via a **UserProfile**.

---

## Table of Contents

- [Features](#features)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Core Concepts](#core-concepts)
  - [Accounts, Users & Roles](#accounts-users--roles)
  - [Onboarding & Invitations](#onboarding--invitations)
  - [Middleware Pipeline](#middleware-pipeline)
  - [Account Status Lifecycle](#account-status-lifecycle)
  - [Billing & Stripe Webhooks](#billing--stripe-webhooks)
  - [Attendance & Leave](#attendance--leave)
  - [Data Retention / GDPR Purge](#data-retention--gdpr-purge)
  - [Localization](#localization)
  - [SEO](#seo)
- [Environment Variables](#environment-variables)
- [Local Setup](#local-setup)
- [Deployment (Railway)](#deployment-railway)
- [Database Design](#database-design)
  - [ERD](#erd)
  - [Accounts life cycle](#accounts-life-cycle)
- [Credits](#credits)

---

## Features

- Multi-tenant account model (one business = one Account, many UserProfiles)
- Owner / Admin / Staff roles with distinct permissions (Admin on plans with
  `max_admins`, e.g. Plus and Premium)
- Email-based authentication via `django-allauth` (mandatory email
  verification by a 6-digit code entered in the signup tab, which also logs
  the user in)
- Brute-force login protection via `django-axes`
- Staff invitation system with expiring, single-use tokens
- Onboarding flow that captures business details, subdivision/country, and
  legal consent
- Employee working-hours tracking (weekly grid, nightshift-aware)
- Leave management (annual leave, sick leave, child sick leave, parental
  leave, special leave) with:
  - Country/subdivision-aware public holiday exclusion
  - Historical subdivision & weekend-work tracking (so past leave is
    calculated with the settings that were actually in effect at the time)
  - Year-over-year carryover and expiry logic
- Owner dashboards: team hours overview, team leave overview, pending leave
  requests, seat management
- Stripe-powered subscription billing (Checkout, plan changes, cancellation,
  webhook-driven state sync)
- Trial period; expired trials and ended subscriptions enter a **read-only
  phase** (view and export only) that can be left at any time by subscribing again
- Self-service data export for account owners (ZIP with CSV and JSON, published
  field schema)
- Scheduled deletion of locked accounts after `LOCKED_PERIOD_DAYS`, keeping only
  the reduced consent proof (GDPR)
- Bilingual UI (German default, English available), with per-user language
  preference persisted across devices. Source texts are German, English lives
  in `locale/en`. allauth's own German texts say "du"; the ones this site
  shows are overridden with "Sie" in `locale_allauth/de` (edited by hand,
  `makemessages` never writes there; `AllauthGermanTests` checks them)
- Maintenance mode switch (env-var controlled)
- Sentry error tracking (production only)

---

## Tech Stack

| Layer            | Technology |
|-------------------|-----------|
| Hosting              | Railway (web, cron and Redis, EU West) + Neon PostgreSQL (Frankfurt) |
| Backend framework  | Django 6.0.8 (Python) |
| Database           | PostgreSQL (via `dj-database-url` / `psycopg2`) |
| Auth               | `django-allauth` |
| Brute-force protection | `django-axes` (logins), `django-ratelimit` (seat management, data export, checkout) |
| Payments           | Stripe (`stripe` Python SDK) |
| Transactional email | `django-anymail` with the Brevo backend (console backend in development) |
| Static files        | WhiteNoise |
| Forms/UI            | `django-crispy-forms` + `crispy-bootstrap5` |
| Countries/holidays   | `django-countries`, `holidays`, `pycountry` |
| Error monitoring     | Sentry (`sentry-sdk`) |
| Frontend             | HTML, CSS, JavaScript (server-rendered Django templates), Bootstrap (self-hosting), Flatpickr (self-hosting) |
| Icons              | Font Awesome - self-hosting |
| Fonts              | Google Fonts - self-hosting |


See `requirements.txt` for exact pinned versions.

---

## Project Structure

```
tagesmappe (project)
 ├── attendance   # working hours, leave requests, leave-year balances
 ├── billing      # Stripe checkout, plan changes, webhooks
 ├── business     # business details (company name, country)
 ├── legal        # consent proof and the legal text templates (AGB, privacy policy, AVV, Impressum, Leistungsbeschreibung)
 ├── pages        # public pages (home, help, legal document pages incl. `/service-description/`) and the authenticated dashboard entry point
 └── profiles     # accounts, user profiles, onboarding, invitations, middleware
```

#### When one of these values changes, update the legal texts accordingly

| Setting | Written into |
|---|---|
| `TRIAL_DAYS`, `TRIAL_MAX_SEATS` | `service_description_text.html` |
| `LOCKED_PERIOD_DAYS` | `avv_text.html`, `service_description_text.html`, `gdpr_text.html` |
| `LOGIN_LOG_RETENTION_DAYS` | `avv_text.html`, `gdpr_text.html` |
| `CONSENT_ARCHIVE_RETENTION_DAYS` | `avv_text.html`, `gdpr_text.html` |
| `INCOMPLETE_SIGNUP_RETENTION_DAYS` | `gdpr_text.html` |
| `SENTRY_TRACES_SAMPLE_RATE` | `gdpr_text.html` (as a percentage) |

### App responsibilities

| App | Responsibility |
|---|---|
| `profiles` | Core tenancy model (`Account`, `UserProfile`, `Invitation`), onboarding, staff consent, invite acceptance/signup linking, seat management, custom middleware |
| `billing` | `SubscriptionPlan` model, Stripe Checkout session creation, plan upgrades/downgrades, cancellation, and all Stripe webhook handling |
| `business` | `BusinessDetails` (company name, country) linked 1:1 to an `Account` |
| `legal` | `ConsentRecord` — immutable proof that a user consented to a specific legal document version at a point in time; `LegalTextSnapshot` (the hashed texts) and `ConsentArchive` (proof kept after the purge); the legal text templates |
| `attendance` | `Leave`, `WorkingHours`, `EmployeeLeaveYear` — daily time tracking and leave/vacation accounting |
| `pages` | Public pages (home, help, legal document pages) and the authenticated dashboard entry point |

---

## Core Concepts

### Accounts, Users & Roles

- Every Django `User` has exactly one `UserProfile` (created automatically
  via a `post_save` signal on `User`).
- A `UserProfile` optionally belongs to an `Account` (`null` until
  onboarding/invite-acceptance is complete).
- `UserProfile.role` is `OWNER` (created the Account during onboarding),
  `STAFF` (joined via an invitation) or `ADMIN` (a staff member the owner
  promoted). Staff and admins are the employees: each takes a seat, the
  owner does not.
- **Admins** see the whole team (hours, absences incl. sick leave, team
  calendar), decide on leave requests except their own and the owner's
  (`Leave.objects.decidable_by`) and edit staff leave agreements only
  (`UserProfile.editable_leave_agreements`). Business details, billing,
  seats and the data export stay with the owner.
- Access is checked with exactly one decorator or mixin per view, both
  including the login check (`business/utils.py`): `owner_required` /
  `OwnerRequiredMixin` for the owner only, `team_admin_required` /
  `TeamAdminRequiredMixin` for the owner or an admin.
- The owner promotes and demotes admins on the seat page
  (`profiles/services.py`). Only active, onboarded staff can be promoted,
  up to `SubscriptionPlan.max_admins` (0 without a plan, so none during the
  trial), and the owner confirms AVV § 8.2 each time (stored as a
  `ConsentRecord`). A switch to a plan with fewer admin places, or the end
  of the subscription, turns every admin back into staff (Stripe
  webhooks).
- `Account` holds subscription/billing state and is the anchor for
  `BusinessDetails`, `Invitation`s, and all staff `UserProfile`s.

### Onboarding & Invitations

- **Owner path:** sign up → enter the 6-digit code from the verification
  email (logs the owner in; valid for `ACCOUNT_EMAIL_VERIFICATION_BY_CODE_TIMEOUT`,
  15 minutes from the first code, which a new code does not extend; email
  and code page show the minutes left; after that, logging in sends a new
  code, see `profiles.views.confirm_email_code`) → `onboarding` view collects business details,
  personal details, and legal consent (AGB, privacy policy, AV contract,
  B2B confirmation) →
  an `Account` is created in `TRIAL` status → owner lands on the dashboard.
- **Staff path:** an owner sends an `Invitation` (email + expiring UUID
  token, valid 7 days) from **Seat Management** → the invitee visits
  `accept_invite/<token>/`, the token is stashed in the session, and they're
  redirected into AllAuth signup (if someone else is logged in, e.g. the
  owner on a shared computer, the link first offers "Abmelden und
  Einladung annehmen", which logs out and returns to the link) → the
  signup page checks the invitation
  again (`profiles.views.SignupView`, same rules as the link:
  `services.invitation_error`); if it was revoked, expired, accepted
  elsewhere or lost its seat in the meantime, the invitee is sent to the
  start page with the reason and no account is created → the email field
  is fixed to the invited address (read-only, and a posted address is
  ignored: `profiles.forms.SignupForm`), so the invitee only sets a
  password and needs no verification code
  (`profiles.adapters.AccountAdapter`: the invite link already proves
  access to that mailbox) → on successful signup, a signal
  (`handle_invite_signup`) links their new `UserProfile` to the inviting
  `Account` as `STAFF` (only if the signup email matches the invite email
  and the invite is still valid) → staff must then complete
  `employee_onboard` before reaching the dashboard.
- **Invitee who already signed up on their own** (e.g. by mistake, so
  the invited address has a user but no `Account` yet): signing up again
  is not possible, so they join while logged in. Opening the invite link
  logged in as that address shows "Einladung annehmen" with the business
  name, and the button (a POST, so a link alone never joins a business)
  makes them `STAFF` via `services.join_account`, the same step the signup
  signal uses → `employee_onboard`. If they open the link while logged
  out and then log in (e.g. after entering a new code), the owner
  onboarding hands over to the invitation once, using the token the link
  stored in the session.
- Removed staff can be **reactivated** by inviting the same email again:
  no invitation is sent, their original `UserProfile` (and all historical
  attendance data) is reactivated in place at once and they get a
  password reset email (`profiles.views._reactivate_employee`). Staff give
  no legal consent and keep their details, so they skip
  `employee_onboard`.

### Middleware Pipeline

Custom middleware runs in this order (`MIDDLEWARE` in `settings.py`;
Django's, allauth's and Axes' own middleware run in between). All but the
first are in `profiles/middleware.py`:

1. **`pages.middleware.CanonicalHostMiddleware`** — first, so the bare
   domain goes to `SITE_URL` in one redirect (see [SEO](#seo)).
2. **`DefaultLanguageMiddleware`** — runs before Django's
   `LocaleMiddleware` and drops the browser's `Accept-Language` header, so
   visitors without a language cookie get German.
3. **`MaintenanceModeMiddleware`** — when `MAINTENANCE_MODE` is enabled,
   serves a 503 maintenance page for every route except `/admin`.
4. **`LanguagePreferenceMiddleware`** — restores a returning user's saved
   `preferred_language` when no language cookie is present yet (e.g. new
   device/browser).
5. **`OnboardingMiddleware`** — sends an owner without an `Account` (except
   superusers) to `/profiles/onboarding/`, and staff or admins who have not
   entered their name yet to `/profiles/employee-onboard/`. An allow-list
   of paths (auth, billing, pricing, legal and public pages, help) stays
   reachable.
6. **`AccountAccessMiddleware`** — runs *after* onboarding, so it can
   assume the user already has an `Account`. Makes `LOCKED` accounts, and
   `TRIAL` accounts whose `trial_end_date` has passed, read-only (see
   [Read-only phase](#read-only-phase-locked)). It does not change the
   status: `lock_expired_trials` does that.

### Account Status Lifecycle

| Status | Meaning | Entered via |
|---|---|---|
| `TRIAL` | Free trial period (`TRIAL_DAYS` set in settings.py) | Account creation at onboarding |
| `ACTIVE` | Paid, subscription in good standing | Successful Stripe checkout / payment recovery |
| `GRACE` | Renewal payment failed, access still allowed | `invoice.payment_failed` webhook |
| `CANCELLED` | User cancelled; access continues until the current billing period ends | `cancel_subscription` view, or `cancel_at_period_end` toggled via Stripe Dashboard |
| `LOCKED` | Read-only (view and export) until the purge after `LOCKED_PERIOD_DAYS`; subscribing again reactivates it | Trial expiry (`lock_expired_trials`, nightly; read-only at once via middleware), or `customer.subscription.deleted` webhook once a cancelled/failed subscription actually ends |

Key billing safety patterns used throughout `billing/views.py` and
`billing/webhooks.py`:
- `select_for_update()` + re-check-inside-transaction to close races between
  the webhook and the user-facing `return_url` completion flow (double
  activation, double emails).
- Idempotency guards on every webhook handler (safe to retry/replay).
- Plan changes go through the **existing** Stripe subscription
  (`change_plan`) rather than creating a new Checkout session, to avoid
  ending up with two live subscriptions for one account.
- A completed checkout only changes a `TRIAL` or `LOCKED` account, and
  only while Stripe still bills its subscription. A Checkout Session
  stays "complete" for good, so an old return URL opened again (browser
  history, a restored tab) must not unlock the account or undo a
  cancellation.
- Creating a Checkout Session expires the customer's other open ones
  (another tab): each could otherwise still be paid for 24 hours and
  start a second subscription. If one still gets through, the webhook
  logs an error naming the subscription to cancel and refund in Stripe.
- The webhook rejects every event (500) while `STRIPE_WH_SECRET` is
  unset, since an empty secret would accept forged events.

### Portfolio notice

Every page built on `base.html` includes `templates/includes/portfolio_notice.html`:
a modal saying that Tagesmappe is a portfolio project (no real data; GDPR
features and SEO content show what a real SaaS could look like; data stored
in the EU, some providers based in the USA). `static/js/base.js` shows it
once per browser tab session (`sessionStorage` key
`tagesmappe-portfolio-notice`, listed in the privacy policy's cookie table).
The checkout overrides the `portfolio_notice` block because it has its own
notice. `data-nosnippet` keeps the text out of search result snippets.

### Billing & Stripe Webhooks

Tagesmappe is a portfolio project, so Stripe runs in **test mode only**:

- Set Stripe test keys and the test-mode webhook secret in the hosting
  environment (`STRIPE_PUBLIC_KEY=pk_test_...`, `STRIPE_SECRET_KEY=sk_test_...`,
  `STRIPE_WH_SECRET` of the test-mode webhook endpoint).
- A live key (`sk_live_`, `rk_live_`, `pk_live_`) fails the system check
  `billing.E001` (`billing/checks.py`), and with it `manage.py migrate` in
  `bin/pre_deploy.sh` (Railway's pre-deploy command), so such a deployment
  stops.
- The checkout page (`billing/checkout.html`) opens a notice the owner has
  to acknowledge ("portfolio project, no real data, test card
  4242 4242 4242 4242") before `checkout.js` loads the Stripe form; a
  banner with the test card stays above the form. The legal texts describe
  the same test checkout; `legal/tests.py` checks that they name the same
  test card.

Handled events (`billing/webhooks.py`):

| Event | Effect |
|---|---|
| `checkout.session.completed` | Activates a `TRIAL`/`LOCKED` account (unless its subscription has already ended), stores Stripe IDs, sends order confirmation email |
| `invoice.paid` | Updates `current_period_end`, restores `ACTIVE` from `GRACE`, refreshes the plan |
| `invoice.payment_failed` | Moves account to `GRACE`, sends payment-failed email |
| `customer.subscription.updated` | Syncs plan changes and cancel/resume toggles (including changes made directly in the Stripe Dashboard) |
| `customer.subscription.deleted` | Locks the account, clears Stripe subscription/plan/period fields, sends access-ended email |

### Attendance & Leave

- `WorkingHours` stores one row per employee per day, with nightshift
  handling (departure time earlier than arrival = next-day departure).
- `Leave` supports the categories `ANNUAL`, `SICK`, `CHILD` (child sick
  leave), `PARENTAL` and `SPECIAL`, full- or half-day, with a request →
  approve/deny workflow and withdrawal. Only annual leave counts against
  the leave balance; no totals are calculated for the other absences.
- Public holidays are excluded from leave-day counts using the `holidays`
  library, resolved per-employee via their business's country and their
  **subdivision at the time** (not necessarily their current subdivision),
  via `SubdivisionHistory`.
- Whether an employee works weekends is similarly tracked historically via
  `WorkWeekendsHistory`, so past leave calculations remain correct even
  after a setting changes.
- `EmployeeLeaveYear` tracks per-year entitlement, carryover from the
  previous year, carryover used/expired (against a country- or
  business-configured deadline), and remaining balance.

### Data Retention / GDPR Purge

#### Account lifecycle

| Stage | Account status | What happens |
|---|---|---|
| Subscription cancelled | `CANCELLED` | Full access until the paid period ends. The owner can export all data in account settings (the export button is shown in every status). |
| Period ended (Stripe `customer.subscription.deleted`) | `LOCKED` | `locked_at` is set and the "access ended" email is sent. The account is **read-only for everyone** (see below). |
| Trial expired | `TRIAL` → `LOCKED` | Read-only immediately (middleware). The `lock_expired_trials` command sets `LOCKED` and `locked_at` (nightly). |
| Locked for more than `settings.LOCKED_PERIOD_DAYS` | account deleted | `purge_locked_accounts` deletes the account completely (see below). |
| Subscribed again at any time before the purge | `ACTIVE` | Checkout sets `ACTIVE` and clears `locked_at`. Nothing was deleted, so the full history and all functions are back. |

#### Scheduled commands

One command, `python manage.py run_daily_jobs`
(`profiles/management/commands/run_daily_jobs.py`), runs them once a night
in this order. The order matters: locking before purging means nothing is
deleted in the run that locks it. The legal texts promise these deletions,
so the job must be scheduled. A failing job does not stop the others; the
run then exits with an error naming it.

| Step | Command | Purpose |
|---|---|---|
| 1 | `lock_expired_trials` | Locks `TRIAL` accounts whose `trial_end_date` has passed. |
| 2 | `purge_locked_accounts` | Deletes expired locked accounts and expired consent archive rows. |
| 3 | `purge_incomplete_signups` | Deletes signups that never got an account (see [Unfinished signups](#unfinished-signups)). |
| 4 | `clearsessions` | Django's own command: deletes expired sessions from the database. |

Scheduling:

- **Railway**: a separate cron service from the same repository, start
  command `python manage.py run_daily_jobs`, cron schedule `0 1 * * *`
  (Railway schedules in UTC). It needs the same environment variables as
  the web service. The process exits when the jobs are done.

#### Read-only phase (`LOCKED`)

`AccountAccessMiddleware` treats an account as read-only if it is `LOCKED`, or
`TRIAL` with an expired `trial_end_date` (so there is no write-access gap
before the nightly job runs).

- Owner and staff can still sign in and **view** everything (`GET`, `HEAD`,
  `OPTIONS`). Any write (`POST`, `PUT`, `PATCH`, `DELETE`) is blocked with a
  message and redirected to the dashboard. The middleware sets
  `request.account_read_only`, which shows a banner and hides action buttons
  and disables forms in the templates.
- These paths stay writable so the owner can subscribe again and users can
  sign in and out: `/billing/`, `/accounts/`, `/profiles/pricing/`,
  `/profiles/set-language/` and `/profiles/employee-onboard/`.
- The owner can still reach account settings and download the data export
  (`/business/export/`). The field list is published at `/data-schema/`.

#### Data Purge

`purge_locked_accounts` deletes every account that is `LOCKED` with
`locked_at` older than `settings.LOCKED_PERIOD_DAYS`. Nothing is anonymised or
kept as a placeholder. Per account it:

1. Copies each user's `ConsentRecord` rows, together with the real email
   address, into `ConsentArchive` (see below), then deletes the
   `ConsentRecord` rows. This has to happen first because
   `ConsentRecord.user_profile` is `on_delete=PROTECT`.
2. Deletes the `User`, which cascades to `UserProfile`, `Leave`,
   `EmployeeLeaveYear`, `WorkingHours`, `SubdivisionHistory`,
   `WorkWeekendsHistory` and allauth's `EmailAddress`.
3. Deletes the `Account` row, which cascades to `BusinessDetails` and any
   remaining `Invitation`s.
4. Deletes the django-axes login records (`AccessLog`, `AccessAttempt`,
    `AccessFailureLog`: username = email, IP address, user agent) of every
    purged user. They have no foreign key to the user, so they would
    otherwise survive the purge.

Stripe keeps its own customer and invoice records. They are not deleted by this
command.

The command is safe to run repeatedly: each account is processed in one
transaction under `select_for_update()` and its status and lock time are
re-checked, so a retried or parallel run does not touch a since-reactivated
account, and a second run finds nothing left to do. Rows from the older
anonymising purge (`Account.data_purged_at` set) are deleted by the same run.
The `data_purged_at` field is no longer used.

`lock_expired_trials` sets `locked_at` to the time of locking, not to the trial
end date. A trial that expired long ago therefore still gets the full
`LOCKED_PERIOD_DAYS` in read-only mode instead of being deleted the same night.

#### Unfinished signups

allauth creates the `User`, its `UserProfile` (owner, no account) and an
unverified `EmailAddress` as soon as the signup form is sent. Without an
`Account`, the lock and purge jobs above never reach these rows.
`purge_incomplete_signups` deletes a signup when:

- the profile has no account and the owner never consented (email not
  confirmed, or onboarding not finished), and
- the signup and the last login (if any) are longer ago than
  `settings.INCOMPLETE_SIGNUP_RETENTION_DAYS` (7).

Deleting the `User` cascades to the profile, its history rows and allauth's
`EmailAddress`. The django-axes records of the user's addresses go too.
Staff and superusers are never deleted. Invited employees are linked to the
employer's account at signup, so they are purged with that account instead.
Each signup is deleted in its own transaction under `select_for_update()` and
re-checked, so a user who finishes onboarding in the meantime is kept. The
number is written into `gdpr_text.html` (section 6.3).

#### Login records (django-axes)

`purge_locked_accounts` also deletes every django-axes record older than
`settings.LOGIN_LOG_RETENTION_DAYS` (30), whatever the account status.
Records of purged users and of deleted unfinished signups go immediately.
The number is written into `avv_text.html` and `gdpr_text.html`; the
tests in `legal/tests.py` fail if a setting and its legal text disagree.

#### Consent proof

- Each consent stores a SHA-256 `document_hash` of the text the user
  accepted. Owners consent to four documents at onboarding:

  | `document_type` | Document | Where the hashed text comes from |
  |---|---|---|
  | `agb` | AGB (Nutzungsbedingungen) | `legal/templates/legal/agb_text.html` |
  | `gdpr` | Datenschutzerklärung (one document, the former Ergänzende Datenschutzhinweise merged in) | `legal/templates/legal/gdpr_text.html` |
  | `avv` | Auftragsverarbeitungsvertrag | `legal/templates/legal/avv_text.html` |
  | `b2b` | B2B checkbox text | `B2B_TEXT` in `legal/utils.py` |

- These documents (`LOCAL_DOCS` in `legal/utils.py`) are hashed from the
  template source and shown on `/agb/`, `/privacy-policy/` and `/avv/`.
  Keep those templates free of template tags (HTML comments are fine,
  they are not part of the hashed text).
- All legal texts are our own, written for Tagesmappe as a free,
  non-commercial portfolio project (no paid plans, users asked to enter
  only made-up data). They no longer come from the IT-Recht Kanzlei, whose
  subscription ended: do not paste their texts, logo or script back in
  (`pages/tests.py` and `legal/tests.py` check this). Write `<br>` and
  `<img ...>` without a trailing slash: the HTML checker flags those.
- The Impressum (`/impressum/`, `legal/templates/legal/impressum_text.html`)
  is translated (English in `locale/en`). It is not a consent document,
  so it is not in `LOCAL_DOCS` and not hashed.
- Bump the "Version x.y - Stand dd.mm.yyyy" line of a text (AGB,
  Datenschutzerklärung, AVV, Leistungsbeschreibung) whenever its wording
  changes. The tests check only that each text has one version line in
  that format, not which version, so nothing reminds you: a changed text
  gets a new hash either way, and the snapshot of each hash keeps the
  exact text that was accepted.
- The Leistungsbeschreibung (`/service-description/`) is linked from the
  AGB page and the footer but is not a separate consent. Older
  `ConsentRecord`s with `service` and `gdpr_supplement` stay as they are;
  `/privacy-supplement/` redirects to the privacy policy, which now
  contains the former supplement.
- One `ConsentRecord` is written per document.
- Staff users do not consent to documents. Their onboarding page only
  links to the privacy texts.

#### Data Transfer

- The app offers a self-service export (ZIP with CSV and JSON, owner only) in account settings, in every account status.
- The account is read-only during the retention period
- The purge deletes the account instead of anonymising it.


### Localization

- Default language `de`, with `en` also supported (`LANGUAGES` in
  `settings.py`). The browser's language is ignored
  (`DefaultLanguageMiddleware`): visitors get German until they pick
  English in the language switcher, which is shown logged out too.
- `set_language` view switches the UI language, sets the language cookie,
  and — for authenticated users — persists the choice to
  `UserProfile.preferred_language` (so it's available outside a
  request/response cycle, e.g. for billing emails). At signup, the
  language the user signed up in is saved there too
  (`profiles.signals.save_signup_language`).
- `LanguagePreferenceMiddleware` restores that saved preference on a new
  browser/device where no language cookie exists yet.
- Emails to someone other than the person on the page (invite accepted,
  leave requests and decisions) and emails sent outside a request (trial
  onboarding, billing webhooks) use the recipient's `preferred_language`;
  the Stripe customer gets the owner's as `preferred_locales`, for
  invoices.
- AGB, Datenschutzerklärung, AVV and Leistungsbeschreibung are German
  only (`lang="de"` on their `<article>`); the Impressum is translated.

### SEO

- **Canonical host:** `SITE_URL` (`https://www.tagesmappe.de`).
  `pages.middleware.CanonicalHostMiddleware` (first in `MIDDLEWARE`)
  301-redirects `GET`/`HEAD` requests on the bare domain to it. `POST`
  requests are never redirected, so webhooks keep working.
- **Canonical tags:** `pages.contexts.seo` provides `site_url` and
  `canonical_url` (`SITE_URL` + path, without query string) to every
  template. `base.html` uses them for `<link rel="canonical">` and Open Graph.
- **`/robots.txt`** is the template `templates/robots.txt`, and
  **`/sitemap.xml`** is `pages/sitemaps.py`. Both take the domain from
  `SITE_URL`, not from the Sites framework.
- **Structured data (JSON-LD)** is built in `pages/structured_data.py` and
  rendered with the tags in `pages/templatetags/seo_tags.py`:
  - Landing page: `Organization`, `WebSite` and `SoftwareApplication`, with
    one `Offer` per active `SubscriptionPlan` (net monthly price).
  - FAQ accordions wrapped in `{% filter faq_json_ld %}` also output an
    `FAQPage`, read from the visible questions and answers.
  - Other public pages: `{% breadcrumb_json_ld _("Name") %}` in the
    `schema` block.
- Every public page has exactly one `<h1>` and its own `<title>` and meta
  description (`PageTitleAndHeadingTests` in `pages/tests.py`).
- Only German is indexed: German and English share the same URLs and
  search engines receive the default language (`de`).
- **Landing pages** for the main keywords: `/arbeitszeiterfassung/`
  (Arbeitszeiterfassung, Zeiterfassung, Arbeitszeit erfassen) and
  `/urlaubsverwaltung/` (Urlaubsverwaltung, Urlaubsplanung, Urlaubstage,
  Abwesenheiten). Translated like the rest of the UI.
- **Ratgeber** (`/ratgeber/`): guides that answer one legal question each
  (e.g. "Ist Arbeitszeiterfassung Pflicht?"), German only like the legal
  texts. `pages/guides.py` lists them and drives the URLs, the overview, the
  sitemap (`lastmod`) and the `Article` JSON-LD. To add a guide, add an entry
  there and a template in `pages/templates/pages/ratgeber/`. When you change
  a guide, update its `modified` date: it is shown as "Stand" on the page.
  Have legal statements checked before publishing.
- **Über uns** (`/ueber-uns/`) names the founder; the homepage `Organization`
  JSON-LD carries the same `founder`.

---

## Environment Variables

Based on `settings.py`, the following environment variables are read at
runtime. **Exact production values (secrets, Stripe keys, etc.) are not
included here** — configure these directly in your hosting environment.

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Django secret key |
| `DEBUG` | Django debug flag |
| `DATABASE_URL` | PostgreSQL connection string (parsed via `dj_database_url`): Neon's direct connection string |
| `DEVELOPMENT` | `true` enables dev-only behavior (console email backend, disables production security headers/Sentry) — **must not** be set on the deploy platform |
| `SENTRY_DSN` | Sentry project DSN (production only) |
| `STRIPE_PUBLIC_KEY` | Stripe publishable key |
| `STRIPE_SECRET_KEY` | Stripe secret key |
| `STRIPE_WH_SECRET` | Stripe webhook signing secret |
| `FROM_EMAIL_NAME`, `FROM_EMAIL_ADDRESS` | Sender name and address of outgoing email (`DEFAULT_FROM_EMAIL`). `FROM_EMAIL_ADDRESS` is required: `settings.py` fails to load without it |
| `BREVO_API_KEY` | Brevo (Sendinblue) API key for `django-anymail` |
| `MAINTENANCE_MODE` | `true` serves the maintenance page for all non-`/admin` routes |
| `REDIS_URL` | Optional. `${{Redis.REDIS_URL}}` on Railway; switches the cache (and so the rate-limit counters) to Redis |
| `RAILWAY_PUBLIC_DOMAIN` | Set by Railway: the service's generated domain is added to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` |

`DEBUG`, `DEVELOPMENT` and `MAINTENANCE_MODE` are only on when set to
`true` (any capitalisation); `1` or `yes` count as off.

A local `env.py` file (imported automatically if present, and not committed)
is a convenient place to set these for local development.

---

## Local Setup

> These steps reflect the standard Django workflow implied by the project's
> dependencies; adjust as needed for your local environment.

```bash
# 1. Clone the repository and enter the project directory
git clone <repository-url>
cd tagesmappe

# 2. Create and activate a virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment variables
#    (create env.py or export the variables listed above)

# 5. Apply migrations
python manage.py migrate

# 6. Create a superuser (for /admin access)
python manage.py createsuperuser

# 7. Run the development server
python manage.py runserver

# 8. Run the tests
python manage.py test
```

Set `DEVELOPMENT=true` in your local environment to use the console email
backend and skip production-only security settings/Sentry initialization.

Migrations do not create the subscription plans. Add the `SubscriptionPlan`
rows (with their Stripe price IDs) in `/admin`, or keep them in
`fixtures/plans.json` (`fixtures/` is gitignored) and run
`python manage.py loaddata plans`.

---

## Deployment (Railway)

The app runs on **Railway** in the region **EU West (Amsterdam)**, the
database on **Neon PostgreSQL** in Frankfurt (`aws-eu-central-1`, Free plan).
The legal texts name exactly this setup (providers, regions, the 6-hour
restore window), so change them together with it.

One Railway project with three services:

| Service | Source | Settings |
|---|---|---|
| Web | this repository | Start command from the `Procfile` (`sh bin/start.sh`). **Pre-deploy command** `sh bin/pre_deploy.sh`. Region EU West. Custom domains `www.tagesmappe.de` and `tagesmappe.de`. |
| Cron | this repository | **Custom start command** `python manage.py run_daily_jobs`, **cron schedule** `0 1 * * *` (UTC). Region EU West. No public domain. |
| Redis | Railway's Redis template | Region EU West. |

- `bin/start.sh` runs `collectstatic`, then Gunicorn on `0.0.0.0:$PORT`.
  Railway's builder (Railpack) does not collect static files, and files
  written by the pre-deploy command are not kept, so this happens at each
  container start. WhiteNoise serves the static assets from the app: in
  production (no `DEVELOPMENT`), `collectstatic` stores hashed,
  gzip-compressed copies (`CompressedManifestStaticFilesStorage`) that
  browsers may cache for a long time. A `{% static %}` reference to a
  missing file raises an error, which `StaticReferenceTests` in
  `pages/tests.py` catches.
- `bin/pre_deploy.sh` runs in a separate container before the new version
  goes live: `migrate` (which also runs the system checks, so a live Stripe
  key stops the deployment, `billing.E001`) and the IndexNow ping. If it
  fails, the old version keeps running.
- Variables: set the ones under [Environment Variables](#environment-variables)
  on the web **and** the cron service (Railway's shared variables help).
  `REDIS_URL` is `${{Redis.REDIS_URL}}`. For `DATABASE_URL` use Neon's
  **direct** connection string (host without `-pooler`); it includes
  `sslmode=require`. The pooled one (PgBouncer in transaction mode) would
  also need `DISABLE_SERVER_SIDE_CURSORS`. Never set `DEVELOPMENT` on
  Railway: production-only settings (SSL redirect, HSTS, secure cookies,
  Sentry) depend on its absence.
- The Python version comes from `.python-version` (3.13). `psycopg2-binary`
  avoids building psycopg2 from source.
- Client IP: Railway's edge proxy sets `X-Real-IP`, which allauth,
  django-axes and `_get_client_ip` (consent records) use. After the first
  deployment, check that a client cannot choose it: make a failed login in
  the browser with the request header `X-Real-IP: 203.0.113.9` added (for
  example with a browser extension that sets request headers), then check
  in `/admin` under Axes "Access failures" that your real IP was recorded,
  not 203.0.113.9.
- Neon's Free plan suspends the database when it is idle, so the first
  request after a pause takes a little longer.
- `run_daily_jobs` runs nightly as the cron service, see
  [Scheduled commands](#scheduled-commands). It runs, in this order:
  - `lock_expired_trials` — locks `TRIAL` accounts whose trial has ended
  - `purge_locked_accounts` — deletes accounts that have been `LOCKED`
    for more than `LOCKED_PERIOD_DAYS`, and expired consent archive rows
  - `purge_incomplete_signups` — deletes signups without an account
    after `INCOMPLETE_SIGNUP_RETENTION_DAYS` without a login
  - `clearsessions` — deletes expired sessions
  - When one account or signup fails, the command logs the error and
    carries on with the others. At the end it exits with an error (exit
    code 1) that names what failed, so the run does not look successful.
  - Check the cron service's recent runs after a deployment (see
    [Data Retention / GDPR Purge](#data-retention--gdpr-purge)).

---

## Database Design

### ERD

`PK` primary key, `FK` foreign key, `UK` unique. Solid lines are foreign keys,
dashed lines are links without a foreign key. Every model has an `id` primary
key; Django's `User` is shown with the fields the project uses.

```mermaid
erDiagram
    User ||--|| UserProfile : "user (O2O, CASCADE)"
    SubscriptionPlan |o--o{ Account : "subscription_plan (nullable, SET_NULL)"
    Account ||--|| BusinessDetails : "account (O2O, CASCADE)"
    Account |o--o{ UserProfile : "account (nullable, SET_NULL)"
    Account ||--o{ Invitation : "account (CASCADE)"

    UserProfile ||--o{ ConsentRecord : "user_profile (PROTECT)"
    UserProfile ||--o{ Leave : "user_profile (CASCADE)"
    UserProfile |o--o{ Leave : "approved_by (nullable, SET_NULL)"
    UserProfile ||--o{ EmployeeLeaveYear : "user_profile (CASCADE)"
    UserProfile ||--o{ WorkingHours : "user_profile (CASCADE)"
    UserProfile ||--o{ WorkWeekendsHistory : "user_profile (CASCADE)"
    UserProfile ||--o{ SubdivisionHistory : "user_profile (CASCADE)"
    UserProfile ||--o{ Invitation : "invited_by (CASCADE)"

    ConsentRecord }o..o| LegalTextSnapshot : "document_hash = text_hash"
    ConsentRecord ||..o| ConsentArchive : "copied on purge"

    User {
        int id PK
        string username UK
        string email
        string password
        string first_name
        string last_name
        bool is_active
        bool is_staff
        bool is_superuser
        datetime date_joined
        datetime last_login
    }

    SubscriptionPlan {
        int id PK
        string plan_key UK "micro, small, plus, premium"
        string display_name
        decimal price_eur
        int max_seats
        int max_admins
        string stripe_price_id
        bool is_active
    }

    Account {
        int id PK
        int subscription_plan_id FK
        string account_status "trial, active, grace, locked, cancelled"
        datetime trial_start_date
        datetime trial_end_date
        datetime subscription_start_date
        datetime current_period_end
        string stripe_customer_id UK
        string stripe_subscription_id UK
        datetime created_at
        datetime locked_at "set when LOCKED, cleared on reactivation"
        datetime data_purged_at "unused since the full purge"
    }

    BusinessDetails {
        int id PK
        int account_id FK, UK
        string name
        string local_tax_id
        string country "default DE"
    }

    UserProfile {
        int id PK
        int user_id FK, UK
        int account_id FK
        string first_name
        string last_name
        bool work_weekends
        string subdivision
        string role "owner, admin, staff"
        string preferred_language "de, en"
        bool has_consented
        bool is_active
        decimal initial_leave_days
        decimal annual_leave_days
        datetime created_at
    }

    Invitation {
        int id PK
        int account_id FK
        int invited_by_id FK
        string email
        uuid token UK
        string status "pending, accepted, expired, revoked"
        datetime expires_at "created_at + 7 days"
        datetime created_at
    }

    ConsentRecord {
        int id PK
        int user_profile_id FK
        string document_type
        string document_hash
        string document_url
        datetime consented_at
        string ip_address
        string user_agent
    }

    ConsentArchive {
        int id PK
        string email
        string ip_address
        string document_type
        string document_hash
        datetime consented_at
        datetime account_locked_at
        datetime archived_at
    }

    LegalTextSnapshot {
        int id PK
        string doc_type
        string text_hash UK
        text text
        datetime first_seen
    }

    Leave {
        int id PK
        int user_profile_id FK
        int approved_by_id FK
        string category "annual, sick, child, parental, special"
        date date_start
        date date_end
        string status "pending, approved, denied, completed, withdrawn"
        string leave_type "full_day, half_day"
        datetime approved_at
        datetime created_at
    }

    EmployeeLeaveYear {
        int id PK
        int user_profile_id FK "unique with year"
        int year "unique with user_profile"
        decimal entitlement_days
        decimal carried_over_days
        decimal carryover_used_days
        decimal carryover_expired_days
        decimal annual_leave_taken_days
        decimal current_year_used_days
        decimal remaining_days
        datetime calculated_at
        datetime created_at
    }

    WorkingHours {
        int id PK
        int user_profile_id FK "unique with workday"
        date workday "unique with user_profile"
        time time_arrived
        time time_departed
        int lunch_duration_minutes
        bool submitted
        datetime created_at
    }

    WorkWeekendsHistory {
        int id PK
        int user_profile_id FK
        bool work_weekends
        date effective_from
        datetime created_at
    }

    SubdivisionHistory {
        int id PK
        int user_profile_id FK
        string subdivision
        date effective_from
        datetime created_at
    }
```

### Accounts life cycle

Rounded boxes are user actions, hexagons are decisions, and the coloured
boxes are the `Account.account_status` values. The scheduled jobs
(`lock_expired_trials`, `purge_locked_accounts`, `purge_incomplete_signups`,
all run nightly by `run_daily_jobs`) are described under
[Scheduled commands](#scheduled-commands).

```mermaid
flowchart TD
    %% ---------- Sign up and trial ----------
    visit([User visits site]) --> try([Clicks 'Kostenlos testen'])
    try --> signup([allauth sign up])
    signup --> verify([Enters 6-digit code from email<br/>logged in automatically])
    verify --> onboard["Onboarding<br/>Consent, business details, profile<br/>trial_end_date = today + TRIAL_DAYS, 23:59:59"]
    onboard --> TRIAL
    signup -. "No code entered or onboarding not finished<br/>No login for INCOMPLETE_SIGNUP_RETENTION_DAYS<br/>nightly purge_incomplete_signups" .-> unfinished["User, profile and email address deleted"]

    TRIAL -- "trial_end_date passed" --> trialRO["Read-only at once<br/>(AccountAccessMiddleware)"]
    trialRO -- "nightly lock_expired_trials" --> lockTrial["Status → LOCKED<br/>locked_at = now"]
    lockTrial --> LOCKED

    %% ---------- Checkout ----------
    TRIAL -- "Owner chooses a plan" --> pricing([Pricing page → chooses plan])
    LOCKED -- "Owner subscribes again" --> pricing
    pricing --> checkout([Embedded Stripe Checkout<br/>card payment, billing address])
    checkout --> eu{{"Billing address in the EU?<br/>checkout.session.completed<br/>or return_url (row lock)"}}
    eu -- No --> reject["Cancel subscription, refund payment<br/>Email: non-EU billing rejected<br/>Status → LOCKED"]
    reject --> LOCKED
    eu -- Yes --> activate["Status → ACTIVE, locked_at cleared<br/>Order confirmation email"]
    activate --> ACTIVE

    %% ---------- Paid subscription ----------
    ACTIVE -- "invoice.paid<br/>current_period_end updated" --> ACTIVE
    ACTIVE -- "invoice.payment_failed" --> toGrace["Status → GRACE<br/>Payment failed email<br/>Full access continues"]
    toGrace --> GRACE
    GRACE --> retry{{"Stripe retries the payment<br/>(Stripe Dashboard retry settings)<br/>Payment successful?"}}
    retry -- "Yes: invoice.paid" --> ACTIVE
    retry -- "No: Stripe ends the subscription" --> ended

    %% ---------- Cancel and resume ----------
    ACTIVE -- "Owner cancels<br/>(app or Stripe Dashboard)" --> cancel["cancel_at_period_end = true<br/>Status → CANCELLED<br/>Cancellation email<br/>Access until period end"]
    GRACE -- "Owner cancels" --> cancel
    cancel --> CANCELLED
    CANCELLED -- "Owner resumes / picks a plan<br/>(change_plan, cancel_at_period_end = false)" --> resume["customer.subscription.updated<br/>Status → ACTIVE<br/>Reactivated email"]
    resume --> ACTIVE
    CANCELLED -- "Period ends" --> ended["customer.subscription.deleted<br/>Status → LOCKED, locked_at = now<br/>Plan and Stripe subscription cleared<br/>Access ended email"]
    ended --> LOCKED

    %% ---------- Change plan ----------
    ACTIVE -- "Owner changes plan" --> seats{{"Active staff + open invitations<br/>> seats of the new plan?"}}
    GRACE -- "Owner changes plan" --> seats
    seats -- Yes --> blocked["Blocked: deactivate staff or<br/>revoke invitations first<br/>Redirect to account settings"]
    seats -- No --> changed["Stripe subscription updated (prorated)<br/>customer.subscription.updated sets the plan<br/>Fewer admin places: all admins → staff<br/>Plan updated email, status unchanged"]

    %% ---------- Locked and purge ----------
    LOCKED --> lockedRO["Read-only for owner and staff<br/>View data, export ZIP, subscribe again"]
    LOCKED -- "Locked longer than LOCKED_PERIOD_DAYS<br/>nightly purge_locked_accounts" --> purge["Consent proof → ConsentArchive<br/>Users, profiles, attendance data,<br/>business details and Account deleted"]
    purge --> deleted([Account deleted])

    classDef status fill:#133453,stroke:#133453,color:#ffffff,font-weight:bold
    classDef trial fill:#1f7a6d,stroke:#1f7a6d,color:#ffffff,font-weight:bold
    classDef warn fill:#f0ad4e,stroke:#c98a2e,color:#222222,font-weight:bold
    classDef locked fill:#b02a37,stroke:#b02a37,color:#ffffff,font-weight:bold
    classDef email fill:#eef4fa,stroke:#133453,color:#222222

    TRIAL[TRIAL]:::trial
    ACTIVE[ACTIVE]:::status
    GRACE[GRACE]:::warn
    CANCELLED[CANCELLED]:::warn
    LOCKED[LOCKED]:::locked
    class day7 email
```


## Credits

| Media | Source |
|---|---|
| Fonts | [Google Fonts](https://fonts.google.com/) - Self-hosting |
| Icons | [Font Awesome](https://fontawesome.com/) - Self-hosting |
| Flag Icons | [FLATICON](https://www.flaticon.com/packs/countrys-flags) created by Magnific - Self-hosting | 