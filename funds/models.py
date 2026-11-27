"""
Fund Management Models

Handles fund accounts (branches) and transactions with approval workflow.
"""
from decimal import Decimal
from django.db import models, transaction as db_transaction
from django.db.models import Sum, Q
from django.core.validators import MinValueValidator
from accounts.models import User


class FundAccount(models.Model):
    """
    Fund account representing a branch or department.
    Example: "Dhaka Branch", "Chittagong Branch", "Main Office"
    """
    name = models.CharField(
        max_length=255,
        unique=True,
        help_text="Account name (e.g., 'Dhaka Branch')"
    )
    code = models.CharField(
        max_length=50,
        unique=True,
        help_text="Short code for the account (e.g., 'DHAKA-001')"
    )
    description = models.TextField(
        blank=True,
        null=True,
        help_text="Account description"
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Whether this account is active"
    )
    
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_fund_accounts'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['name']
        verbose_name = "Fund Account"
        verbose_name_plural = "Fund Accounts"
        indexes = [
            models.Index(fields=['code']),
            models.Index(fields=['is_active']),
        ]
    
    def __str__(self):
        return f"{self.name} ({self.code})"
    
    @property
    def current_balance(self) -> Decimal:
        """
        Calculate current balance from all approved transactions.
        Deposits increase balance, credits decrease balance.
        """
        approved_transactions = self.transactions.filter(
            status=TransactionStatus.APPROVED
        )
        
        deposits = approved_transactions.filter(
            transaction_type=TransactionType.DEPOSIT
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        
        credits = approved_transactions.filter(
            transaction_type=TransactionType.CREDIT
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        
        return deposits - credits
    
    @property
    def pending_balance_change(self) -> Decimal:
        """
        Calculate pending balance change from pending transactions.
        """
        pending_transactions = self.transactions.filter(
            status=TransactionStatus.PENDING
        )
        
        pending_deposits = pending_transactions.filter(
            transaction_type=TransactionType.DEPOSIT
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        
        pending_credits = pending_transactions.filter(
            transaction_type=TransactionType.CREDIT
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        
        return pending_deposits - pending_credits


class TransactionType(models.TextChoices):
    """Transaction type choices"""
    DEPOSIT = 'deposit', 'Deposit'
    CREDIT = 'credit', 'Credit'


class TransactionCategory(models.TextChoices):
    """Transaction category choices"""
    DONATION = 'donation', 'Donation'
    CHARITY = 'charity', 'Charity'
    SALARY = 'salary', 'Salary'
    EXPENSE = 'expense', 'Expense'
    INCOME = 'income', 'Income'
    OTHER = 'other', 'Other'


class TransactionStatus(models.TextChoices):
    """Transaction approval status"""
    PENDING = 'pending', 'Pending Approval'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Rejected'
    CANCELLED = 'cancelled', 'Cancelled'


class Transaction(models.Model):
    """
    Financial transaction in a fund account.
    
    All transactions require super admin approval before being applied
    to the account balance.
    """
    account = models.ForeignKey(
        FundAccount,
        on_delete=models.PROTECT,
        related_name='transactions',
        help_text="Fund account this transaction belongs to"
    )
    
    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionType.choices,
        help_text="Deposit (money in) or Credit (money out)"
    )
    
    category = models.CharField(
        max_length=20,
        choices=TransactionCategory.choices,
        default=TransactionCategory.OTHER,
        help_text="Transaction category"
    )
    
    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text="Transaction amount (must be positive)"
    )
    
    description = models.TextField(
        help_text="Description of the transaction"
    )
    
    status = models.CharField(
        max_length=20,
        choices=TransactionStatus.choices,
        default=TransactionStatus.PENDING,
        db_index=True,
        help_text="Approval status"
    )
    
    # User tracking
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_transactions',
        help_text="User who created this transaction"
    )
    
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_transactions',
        help_text="Super admin who approved/rejected this transaction"
    )
    
    rejection_reason = models.TextField(
        blank=True,
        null=True,
        help_text="Reason for rejection (if rejected)"
    )
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = "Transaction"
        verbose_name_plural = "Transactions"
        indexes = [
            models.Index(fields=['account', 'status']),
            models.Index(fields=['status', 'created_at']),
            models.Index(fields=['category', 'status']),
        ]
    
    def __str__(self):
        return f"{self.account.name} - {self.get_transaction_type_display()} {self.amount} ({self.status})"
    
    @staticmethod
    def _can_approve(user) -> bool:
        """Super admins, or users explicitly granted TRANSACTION_APPROVE."""
        return bool(
            getattr(user, "is_super_admin", False)
            or (hasattr(user, "has_permission_code") and user.has_permission_code('TRANSACTION_APPROVE'))
        )

    def approve(self, approved_by: User):
        """
        Approve this transaction.
        Requires super admin OR the TRANSACTION_APPROVE permission code
        (matching the view-level check). Self-approval is blocked unless
        the approver is a super admin (separation of duties). Locks the
        row for the duration of the state transition so two concurrent
        approvals can't both succeed.
        """
        if not self._can_approve(approved_by):
            raise ValueError("Only super admins or users with TRANSACTION_APPROVE permission can approve transactions")

        if not approved_by.is_super_admin and self.created_by_id == approved_by.id:
            raise ValueError("You cannot approve a transaction you created yourself")

        from django.utils import timezone

        with db_transaction.atomic():
            locked = Transaction.objects.select_for_update().get(pk=self.pk)

            if locked.status != TransactionStatus.PENDING:
                raise ValueError(f"Cannot approve transaction with status: {locked.status}")

            locked.status = TransactionStatus.APPROVED
            locked.approved_by = approved_by
            locked.approved_at = timezone.now()
            locked.rejection_reason = None
            locked.save(update_fields=['status', 'approved_by', 'approved_at', 'rejection_reason', 'updated_at'])

        self.status = locked.status
        self.approved_by = locked.approved_by
        self.approved_at = locked.approved_at
        self.rejection_reason = locked.rejection_reason

    def reject(self, rejected_by: User, reason: str):
        """
        Reject this transaction.
        Requires super admin OR the TRANSACTION_APPROVE permission code
        (matching the view-level check). Locks the row for the duration
        of the state transition so two concurrent decisions can't both
        succeed.
        """
        if not self._can_approve(rejected_by):
            raise ValueError("Only super admins or users with TRANSACTION_APPROVE permission can reject transactions")

        from django.utils import timezone

        with db_transaction.atomic():
            locked = Transaction.objects.select_for_update().get(pk=self.pk)

            if locked.status != TransactionStatus.PENDING:
                raise ValueError(f"Cannot reject transaction with status: {locked.status}")

            locked.status = TransactionStatus.REJECTED
            locked.approved_by = rejected_by
            locked.approved_at = timezone.now()
            locked.rejection_reason = reason
            locked.save(update_fields=['status', 'approved_by', 'approved_at', 'rejection_reason', 'updated_at'])

        self.status = locked.status
        self.approved_by = locked.approved_by
        self.approved_at = locked.approved_at
        self.rejection_reason = locked.rejection_reason

    def cancel(self, cancelled_by: User):
        """
        Cancel a pending transaction.
        Can be done by creator or super admin. Locks the row for the
        duration of the state transition so a concurrent approve/reject
        can't race with the cancel.
        """
        if not (cancelled_by.is_super_admin or cancelled_by == self.created_by):
            raise ValueError("Only creator or super admin can cancel transactions")

        with db_transaction.atomic():
            locked = Transaction.objects.select_for_update().get(pk=self.pk)

            if locked.status != TransactionStatus.PENDING:
                raise ValueError(f"Cannot cancel transaction with status: {locked.status}")

            locked.status = TransactionStatus.CANCELLED
            locked.save(update_fields=['status', 'updated_at'])

        self.status = locked.status
    
    @property
    def is_pending(self) -> bool:
        return self.status == TransactionStatus.PENDING
    
    @property
    def is_approved(self) -> bool:
        return self.status == TransactionStatus.APPROVED
