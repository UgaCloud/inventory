"""
Selling while the internet is down (app/services/offline.py).

Each browser that sells offline is an OfflineDevice with a short code (T1,
T2, ...) that goes into its receipt numbers, so two devices never print the
same number. What it recorded offline is sent when the connection is back;
anything a manager should look at becomes an OfflineIssue.
"""
from django.conf import settings
from django.db import models


class OfflineDevice(models.Model):
    code = models.CharField(max_length=10, unique=True)
    label = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                   related_name='offline_devices')
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return self.code + (f' ({self.label})' if self.label else '')


class OfflineIssue(models.Model):
    STOCK_SHORT, CREDIT_LIMIT, LATE, PRICE = 'stock_short', 'credit_limit', 'late', 'price'
    KIND_CHOICES = [
        (STOCK_SHORT, 'Sold more than the stock records showed'),
        (CREDIT_LIMIT, 'Customer went over their credit limit'),
        (LATE, 'Reached the books on a later day'),
        (PRICE, 'Sold below the price list'),
    ]
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    sale = models.ForeignKey('app.Sales', on_delete=models.CASCADE, null=True, blank=True,
                             related_name='offline_issues')
    payment = models.ForeignKey('app.Payment', on_delete=models.CASCADE, null=True, blank=True,
                                related_name='offline_issues')
    store = models.ForeignKey('app.StoreLocation', on_delete=models.CASCADE)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                    blank=True, related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['resolved_at', '-created_at']
        indexes = [models.Index(fields=['resolved_at', 'store'])]

    def __str__(self):
        return f'{self.get_kind_display()}: {self.message[:60]}'


__all__ = ['OfflineDevice', 'OfflineIssue']
