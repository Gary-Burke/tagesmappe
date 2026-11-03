from django.http import HttpResponseServerError
from django.shortcuts import render
from django.template import loader


def handler500(request):
    try:
        return render(request, 'errors/500.html', status=500)
    except Exception:
        # DB unreachable etc.: render a page with no request context
        template = loader.get_template('errors/500_plain.html')
        return HttpResponseServerError(template.render())


def handler404(request, exception):
    return render(request, 'errors/404.html', status=404)
