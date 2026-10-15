web: gunicorn tagesmappe.wsgi --log-file - --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" %(L)s'
postdeploy: bash bin/post_deploy.sh