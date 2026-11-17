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
- Hosting platform Heroku (EU region) with the PostgreSQL database on Neon (free plan, AWS Frankfurt). No scheduler: the maintenance commands (lock, purge, onboarding emails) are run by hand. Stripe for payments (embedded checkout page, card only, subscription mode) and Brevo for emails. The UI is German and English. The AGB, Datenschutz, AVV, Leistungsbeschreibung and Impressum texts are our own (not from the IT-Recht Kanzlei, whose subscription was cancelled) and live as templates in legal/templates/legal/; AGB, Datenschutz and AVV are hashed in legal/utils.py.
