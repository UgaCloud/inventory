from django.utils import timezone
from django import forms
from app.constants import BANK_MONEY_SOURCES
from app.models.finance import BankAccount, BankTransaction

class BankAccountForm(forms.ModelForm):
    class Meta:
        model = BankAccount
        fields = ['name', 'account_number', 'bank_name', 'opening_balance', 'is_active', 'note']

class BankTransactionForm(forms.ModelForm):
    # Asked every time: it decides whether a deposit / withdrawal moves cash
    # out of / into a store's till (see app/services/cash_flows.py)
    money_source = forms.ChoiceField(
        label='Money from / to',
        choices=[('', 'Select where the money came from or went to')] + BANK_MONEY_SOURCES,
        required=False,
        help_text="Deposits and withdrawals only. 'Till' moves cash between a store's till and the bank.")

    class Meta:
        model = BankTransaction
        fields = [
            'bank_account', 'store', 'date', 'transaction_type', 'money_source', 'amount',
            'reference', 'user', 'note',
        ]
        widgets = {'date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d')}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.initial.pop('money_source', None)
            self.fields['money_source'].initial = ''
        # Defaults to today; fill it in to backdate a transaction
        self.fields['date'].required = False
        self.fields['date'].initial = timezone.localdate

    def clean_date(self):
        return self.cleaned_data.get('date') or timezone.localdate()

    def clean_amount(self):
        amount = self.cleaned_data.get('amount')
        if amount is not None and amount <= 0:
            raise forms.ValidationError('Enter the amount as a positive number; the type says which way it went.')
        return amount

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get('transaction_type')
        if kind in ('DEPOSIT', 'WITHDRAWAL'):
            if not cleaned.get('money_source'):
                self.add_error('money_source', 'Say whether this money came from / went to a store till, or from / out of the business.')
        else:
            cleaned['money_source'] = 'EXTERNAL'
        return cleaned
        
