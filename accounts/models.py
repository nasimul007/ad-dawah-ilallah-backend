from django.db import models
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.utils.text import slugify

from accounts.manager import UserManager
from institutions.models import Institution

SUPER_ADMIN_ROLE_CODE = "super_admin"
STUDENT_ROLE_CODE = "student"


class User(AbstractBaseUser, PermissionsMixin):
    # Core login field
    username = models.CharField(max_length=100, unique=True)

    # Optional contact fields
    phone = models.CharField(max_length=25, null=True, blank=True)
    email = models.EmailField(max_length=150, null=True, blank=True)

    # Basic profile data
    full_name = models.CharField(max_length=150)
    gender = models.CharField(max_length=10, null=True, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    profile_photo = models.CharField(max_length=500, null=True, blank=True)

    address = models.TextField(null=True, blank=True)
    emergency_contact_name = models.CharField(max_length=150, null=True, blank=True)
    emergency_contact_phone = models.CharField(max_length=25, null=True, blank=True)

    notes = models.TextField(null=True, blank=True)

    # Django-required fields
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)  # allows admin panel access

    roles = models.ManyToManyField(
        "Role",
        blank=True,
        related_name="users",
    )

    institution = models.ForeignKey(
        Institution,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "username"    # login with username
    REQUIRED_FIELDS = []           # for createsuperuser

    def __str__(self):
        return f"{self.full_name} ({self.username})"

    # ------------------------------------------------------------------
    # RBAC resolution
    #
    # Roles are matched on their immutable `code` (e.g. "super_admin",
    # "student"), never on the human-editable display `name`. Role and
    # permission codes are loaded once per User instance (i.e. once per
    # request) and cached, so permission checks don't issue a query each.
    # Call `invalidate_rbac_cache()` after changing a user's roles in-process.
    # ------------------------------------------------------------------

    @property
    def role_codes(self) -> frozenset:
        cached = getattr(self, "_role_codes_cache", None)
        if cached is None:
            cached = frozenset(self.roles.values_list("code", flat=True))
            self._role_codes_cache = cached
        return cached

    @property
    def permission_codes(self) -> frozenset:
        cached = getattr(self, "_permission_codes_cache", None)
        if cached is None:
            cached = frozenset(
                Permission.objects.filter(roles__users=self)
                .values_list("code", flat=True)
                .distinct()
            )
            self._permission_codes_cache = cached
        return cached

    def invalidate_rbac_cache(self) -> None:
        self.__dict__.pop("_role_codes_cache", None)
        self.__dict__.pop("_permission_codes_cache", None)

    @property
    def is_super_admin(self) -> bool:
        """
        Treat either Django superuser OR having the 'super_admin' role
        as full-access super admin.
        """
        if self.is_superuser:
            return True

        return SUPER_ADMIN_ROLE_CODE in self.role_codes

    def has_permission_code(self, code: str) -> bool:
        """
        Check if user has a specific permission code via any of their roles.
        Super admin always returns True.
        """
        if not self.is_active:
            return False

        if self.is_super_admin:
            return True

        return code in self.permission_codes

    def has_role_code(self, role_code: str) -> bool:
        return role_code in self.role_codes

    def effective_permission_codes(self) -> list:
        """All permission codes the user effectively holds (all, for super admins)."""
        if not self.is_active:
            return []
        if self.is_super_admin:
            return sorted(Permission.objects.values_list("code", flat=True))
        return sorted(self.permission_codes)


class Role(models.Model):
    name = models.CharField(max_length=50, unique=True)
    code = models.CharField(max_length=50, unique=True, editable=False)
    description = models.TextField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Many permissions under one role
    permissions = models.ManyToManyField(
        "Permission",
        blank=True,
        related_name="roles",
    )

    def save(self, *args, **kwargs):
        # Derive the code from the name once, on creation. The code is the
        # stable identifier the RBAC checks match on, so renaming a role
        # ("Student" -> "Learner") must never change it.
        if not self.code:
            self.code = slugify(self.name).replace("-", "_")
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Permission(models.Model):
    code = models.CharField(max_length=100, unique=True)   # e.g. COURSE_CREATE
    module = models.CharField(max_length=50)               # e.g. courses, finance
    description = models.TextField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.module}: {self.code}"