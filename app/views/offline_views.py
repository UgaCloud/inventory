"""
Selling while the internet is down (app/services/offline.py).

- /offline/            the offline page: a fixed shell with no user data, so
                       the service worker can keep it and open it with no
                       connection; everything it shows comes from the browser
- /sw.js               the service worker (at the root so it covers every page)
- /offline/data/       what the browser keeps for offline use (JSON)
- /offline/device/     this browser's device code and last receipt numbers
- /offline/send/sale/, /offline/send/payment/   one waiting record each
- /offline/issues/     managers: offline sales and payments to check
"""
import hashlib
import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from app.services import offline
from app.services.notifications import user_stores
from app.services.restock import is_manager

# Files the offline page needs, kept by the service worker
SHELL_STATIC = [
    'assets/css/bootstrap.min.css',
    'assets/css/offline.css',
    'assets/js/offline-db.js',
    'assets/js/offline-app.js',
    'assets/img/favicon.png',
]


def _shell_version():
    """Changes whenever a kept file or the page changes, so the service worker picks them up again."""
    digest = hashlib.sha256()
    for path in SHELL_STATIC:
        found = finders.find(path)
        if found:
            with open(found, 'rb') as f:
                digest.update(f.read())
    digest.update(render_to_string('offline/app.html', {'static_files': {}}).encode())
    return digest.hexdigest()[:12]


def _static_urls():
    return {path.rsplit('/', 1)[-1].replace('.', '_').replace('-', '_'): static(path) for path in SHELL_STATIC}


@require_safe
def offline_page(request):
    """The page itself holds nothing private: it reads what this browser kept."""
    from django.middleware.csrf import get_token
    get_token(request)                   # sending needs the CSRF cookie
    response = render(request, 'offline/app.html', {'static_files': _static_urls()})
    response['Cache-Control'] = 'no-cache'
    return response


@require_safe
def service_worker(request):
    body = render_to_string('offline/sw.js', {
        'version': _shell_version(),
        'shell': json.dumps(['/offline/'] + [static(p) for p in SHELL_STATIC]),
    })
    response = HttpResponse(body, content_type='application/javascript')
    response['Cache-Control'] = 'no-cache'
    response['Service-Worker-Allowed'] = '/'
    return response


@login_required
@never_cache
@require_safe
def data_view(request):
    if not (offline.can_sell(request.user) or offline.can_take_customer_payments(request.user)):
        raise PermissionDenied('Your role does not include selling or customer payments.')
    return JsonResponse(offline.catalogue(request.user))


def _body(request):
    try:
        return json.loads(request.body or b'{}')
    except ValueError:
        return None


@login_required
@require_POST
def device_view(request):
    data = _body(request)
    if data is None:
        return JsonResponse({'ok': False, 'message': 'Broken request.'}, status=400)
    try:
        device = offline.register_device(request.user, data.get('code'), str(data.get('label') or ''))
    except offline.Refused as e:
        return JsonResponse({'ok': False, 'message': str(e)}, status=409)
    return JsonResponse({'ok': True, 'code': device.code, 'last_numbers': offline.last_numbers(device)})


def _send(request, record):
    data = _body(request)
    if data is None:
        return JsonResponse({'ok': False, 'message': 'Broken request.'}, status=400)
    try:
        obj, created = record(request.user, data)
    except offline.Refused as e:
        # 409: the device keeps it and shows why; nothing was recorded
        return JsonResponse({'ok': False, 'message': str(e)}, status=409)
    return JsonResponse({'ok': True, 'created': created, 'id': obj.pk,
                         'issues': [i.message for i in obj.offline_issues.all()]})


@login_required
@require_POST
def send_sale_view(request):
    return _send(request, offline.sync_sale)


@login_required
@require_POST
def send_payment_view(request):
    return _send(request, offline.sync_payment)


@login_required
def issues_view(request):
    if not is_manager(request.user):
        raise PermissionDenied('Only managers check offline sales.')
    stores = user_stores(request.user)
    if request.method == 'POST':
        issue = get_object_or_404(offline.OfflineIssue, pk=request.POST.get('issue') or 0, store__in=stores,
                                  resolved_at__isnull=True)
        issue.resolved_by, issue.resolved_at = request.user, timezone.now()
        issue.save(update_fields=['resolved_by', 'resolved_at'])
        messages.success(request, 'Marked as checked.')
        return redirect('offline_issues')
    checked = (offline.OfflineIssue.objects.filter(resolved_at__isnull=False, store__in=stores)
               .select_related('sale', 'payment__customer', 'resolved_by').order_by('-resolved_at')[:20])
    return render(request, 'offline/issues.html', {'issues': offline.open_issues(stores), 'checked': checked})
