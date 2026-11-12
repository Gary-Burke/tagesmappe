# Claude Code Project Rules

## Branch Strategy
- Never commit or push directly to the `main` branch.
- Before making changes, always create a new feature branch using the format `claude/your-feature-name`.
- Commit your work to this feature branch and push it to the remote repository.
- Make multiple commits on PR grouped by feature/topic as needed.
- Automatically open a Pull Request (PR) from your feature branch to `main` once changes are pushed.

## Environment & Commands
Use these commands inside your cloud sandbox to inspect, build, and test the project. Do not modify remote files or databases:
- **Dependency Management:** Use `pip install -r requirements.txt` for Python packages. Use `npm install` for JavaScript packages.
- **Django Development Server:** `python manage.py runserver`
- **Database Migrations (Check-only):** Run `python manage.py makemigrations --check` or `python manage.py showmigrations`. Do not run live migrations against production.
- **Testing:** Run Python tests with `python manage.py test`. Run JS tests with `npm test`.
- **Code Quality:** Run `flake8` for Python linting. Run `npm run lint` for JavaScript.

## Code Style & Architecture
- **Python / Django:** Adhere to PEP 8 standards. Keep Django views thin and encapsulate business logic inside models, services, or selectors.
- **JavaScript:** Follow modern ES6+ syntax. Prioritize clean, asynchronous code (`async/await`) and avoid legacy global variables.
- **Security:** Never hardcode secret keys, API tokens, or credentials. Use `django-environ` or `os.environ` to read values from environment variables.

# Project Context

- Tagesmappe is a Django SaaS for working-time tracking and leave management for small businesses. 
- Designed for Germany but available in EU.
- Apps: attendance, billing, business, legal, pages, profiles. 
- Hosting: Railway (EU West, Amsterdam) with a Neon Postgres database (Frankfurt, Free plan, 6-hour restore window); previously Scalingo. Web service: Procfile (sh bin/start.sh runs collectstatic, then Gunicorn on $PORT) with pre-deploy command sh bin/pre_deploy.sh (migrate, IndexNow); Railway's edge sets X-Real-IP; Redis via REDIS_URL. See README, Deployment (Railway). Nightly jobs run as one command, python manage.py run_daily_jobs (a Railway cron service, 0 1 * * * UTC); the deletions it performs are promised in the legal texts, so it must stay scheduled. A portfolio notice modal is shown once per browser session (templates/includes/portfolio_notice.html). Stripe for payments in test mode only (embedded checkout page, card only, subscription mode; live keys fail the billing.E001 system check) and Brevo for emails. The UI is German and English. The project is now a free, non-commercial portfolio project. The legal texts (AGB, Datenschutzerklärung, AVV, Leistungsbeschreibung, Impressum) are our own, no longer from the IT-Recht Kanzlei, and live as templates in legal/templates/legal/; AGB, Datenschutzerklärung and AVV are hashed in legal/utils.py.
