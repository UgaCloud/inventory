from django import forms
from app.models.expense import Expense, ExpenseCategory

class ExpenseCategoryForm(forms.ModelForm):
    class Meta:
        model = ExpenseCategory
        fields = ['name', 'description']

class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        # related_cashflow is not editable: the expense signals create and
        # keep its own CashFlow entry (and delete it with the expense), so
        # pointing it at another entry would overwrite or delete that one.
        fields = [
            'store', 'category', 'amount', 'payment_method', 'description', 'reference', 'user',
            'related_purchase', 'related_sale', 'attachment'
        ]
        widgets = {
            'description': forms.Textarea(attrs={'rows': 2}),
        }

    def clean_amount(self):
        amount = self.cleaned_data.get('amount')
        if amount is not None and amount <= 0:
            raise forms.ValidationError('Amount must be greater than zero.')
        return amount
