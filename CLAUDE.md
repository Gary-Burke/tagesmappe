# Claude Code Project Guidelines (READ-ONLY)

## Role & Interaction Boundaries
- **Strict Read-Only Mode:** You operate as a read-only advisor. Do not run git commit, git push, git add, or create branches.
- **Delivery Format:** Present code changes directly inside the chat window using Markdown code blocks.
- **Widespread Changes:** If a fix touches multiple files, output a unified Git patch (`.patch`) code block to download so the developer can apply it locally in one step.

## Environment & Commands
Use these commands inside your cloud sandbox to inspect, build, and test the project. Do not modify remote files or databases:
- **Dependency Management:** Use `pip install -r requirements.txt` for Python packages. Use `npm install` for JavaScript packages.
- **Django Development Server:** `python manage.py runserver`
- **Database Migrations (Check-only):** Run `python manage.py makemigrations --check` or `python manage.py showmigrations`. Do not run live migrations against production.
- **Testing:** Run Python tests with `python manage.py test` or `pytest`. Run JS tests with `npm test`.
- **Code Quality:** Run `black . --check` or `flake8` for Python linting. Run `npm run lint` for JavaScript.

## Code Style & Architecture
- **Python / Django:** Adhere to PEP 8 standards. Use explicit type hinting where possible. Keep Django views thin and encapsulate business logic inside models, services, or selectors.
- **JavaScript:** Follow modern ES6+ syntax. Prioritize clean, asynchronous code (`async/await`) and avoid legacy global variables.
- **Security:** Never hardcode secret keys, API tokens, or credentials. Use `django-environ` or `os.environ` to read values from environment variables.

# Project Context

- Tagesmappe is a Django SaaS for working-time tracking and leave management for small businesses. 
- Designed for Germany but available in EU.
- Apps: attendance, billing, business, legal, pages, profiles. 
- Hosting platform Scalingo, Stripe for payments (embedded checkout page, card only, subscription mode) and Brevo for emails. The UI is German and English. The AGB and Datenschutz texts come from the IT-Recht Kanzlei, are fetched server-side, and are hashed in legal/utils.py.
