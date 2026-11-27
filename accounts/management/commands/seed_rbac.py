"""
Idempotently seed the permission catalogue and the built-in roles.

    python manage.py seed_rbac           # add anything missing, keep customisations
    python manage.py seed_rbac --reset   # make built-in roles match exactly

Roles are matched on their immutable `code`; existing display names are
left untouched. Safe to run on every deploy.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import Permission, Role

# code -> (module, description)
PERMISSIONS = {
    "SYSTEM_VIEW_AUDIT_LOGS": ("system", "View audit logs"),
    "USER_MANAGEMENT": ("users", "Manage users and roles in own institution"),
    "BILLING_VIEW": ("billing", "View billing"),
    "BILLING_MANAGE_INVOICES": ("billing", "Manage invoices"),
    "BILLING_RECORD_PAYMENTS": ("billing", "Record payments"),
    "COURSES_VIEW": ("courses", "Staff-level read access to institution academics"),
    "COURSES_MANAGE": ("courses", "Create and edit courses, enrollments, routines, grading"),
    "COURSES_OFFER": ("courses", "Manage course offerings"),
    "CLASS_MANAGE": ("classes", "Manage class sessions"),
    "CLASS_MATERIALS_MANAGE": ("materials", "Manage class materials"),
    "EXAM_MANAGE": ("exams", "Manage exams"),
    "ATTENDANCE_MANAGE": ("attendance", "Mark attendance"),
    "ASSIGNMENTS_MANAGE": ("assignments", "Manage assignments"),
    "ASSIGNMENTS_GRADE": ("assignments", "Grade assignments"),
    "EXAMS_GRADE": ("exams", "Grade exams"),
    "INSTITUTION_MANAGE": ("institution", "Manage institutions and departments"),
    "ACADEMIC_TERM_VIEW": ("academics", "View academic terms"),
    "ACADEMIC_TERM_MANAGE": ("academics", "Manage academic terms"),
    "FUND_ACCOUNT_VIEW": ("funds", "View fund accounts"),
    "FUND_ACCOUNT_MANAGE": ("funds", "Manage fund accounts"),
    "TRANSACTION_VIEW": ("funds", "View own transactions"),
    "TRANSACTION_VIEW_ALL": ("funds", "View all transactions"),
    "TRANSACTION_CREATE": ("funds", "Create transactions"),
    "TRANSACTION_APPROVE": ("funds", "Approve transactions"),
    # Added with the RBAC foundation work
    "LEARNER_ACCESS": ("learning", "Student access to own courses, schedule, assignments and results"),
    "CONTENT_MANAGE": ("content", "Manage public site content (news, activities, branches, landing courses)"),
    "FORMS_VIEW": ("content", "View public registration form responses"),
    "VIDEO_UPLOAD": ("videos", "Upload lesson videos"),
    "VIDEO_MANAGE": ("videos", "Manage lesson videos"),
    "DEPARTMENT_MANAGE": ("institution", "Manage departments of own institution"),
    # EdTech platform (phases 3-6)
    "ENROLLMENT_REVIEW": ("catalog", "Review self-enrollment requests and manual payments"),
    "CATALOG_MANAGE": ("catalog", "Manage the course catalog listings, prices and coupons"),
    "ANNOUNCEMENTS_MANAGE": ("engagement", "Post announcements to offerings or the institution"),
    "REVIEWS_MODERATE": ("engagement", "Moderate course reviews and lesson Q&A"),
    "CERTIFICATES_MANAGE": ("learning", "Issue and revoke certificates"),
    "ANALYTICS_VIEW": ("analytics", "View institution analytics dashboards"),
    "OFFERINGS_MANAGE_ALL": ("courses", "Manage every course offering in own institution, not only ones taught"),
}

INSTRUCTOR_PERMISSIONS = [
    "COURSES_VIEW", "COURSES_MANAGE", "COURSES_OFFER", "ACADEMIC_TERM_VIEW",
    "CLASS_MANAGE", "CLASS_MATERIALS_MANAGE", "ATTENDANCE_MANAGE",
    "ASSIGNMENTS_MANAGE", "ASSIGNMENTS_GRADE", "EXAM_MANAGE", "EXAMS_GRADE",
    "VIDEO_UPLOAD", "ANNOUNCEMENTS_MANAGE",
]

INSTITUTION_ADMIN_PERMISSIONS = sorted(
    set(PERMISSIONS) - {"SYSTEM_VIEW_AUDIT_LOGS", "INSTITUTION_MANAGE", "LEARNER_ACCESS"}
)

# code -> (default display name, description, permission codes)
ROLES = {
    "super_admin": ("Super Admin", "Full access to the whole platform", sorted(PERMISSIONS)),
    "institution_admin": (
        "Institution Admin",
        "Runs one institution: users, academics, content, funds",
        INSTITUTION_ADMIN_PERMISSIONS,
    ),
    "instructor": ("Instructor", "Teaches course offerings", INSTRUCTOR_PERMISSIONS),
    "student": ("Student", "Learner", ["LEARNER_ACCESS"]),
}


class Command(BaseCommand):
    help = "Seed permission codes and built-in roles (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Set built-in roles' permissions exactly (removes extras).",
        )

    @transaction.atomic
    def handle(self, *args, reset=False, **options):
        created_perms = 0
        for code, (module, description) in PERMISSIONS.items():
            _, created = Permission.objects.get_or_create(
                code=code, defaults={"module": module, "description": description}
            )
            created_perms += int(created)

        perms_by_code = {p.code: p for p in Permission.objects.filter(code__in=PERMISSIONS)}

        for code, (name, description, perm_codes) in ROLES.items():
            role = Role.objects.filter(code=code).first()
            if role is None:
                # A role may exist under the same name with a legacy/empty code.
                role = Role.objects.filter(name__iexact=name).first()
                if role is not None and not role.code:
                    Role.objects.filter(pk=role.pk).update(code=code)
                    role.code = code
                elif role is not None:
                    role = None
            if role is None:
                if Role.objects.filter(name__iexact=name).exists():
                    # Display name taken by an unrelated custom role.
                    name = f"{name} ({code})"
                role = Role(name=name, code=code, description=description)
                role.save()
                self.stdout.write(f"created role {code}")

            wanted = [perms_by_code[c] for c in perm_codes]
            if reset:
                role.permissions.set(wanted)
            else:
                role.permissions.add(*wanted)

        self.stdout.write(self.style.SUCCESS(
            f"RBAC seeded: {created_perms} new permission(s), {len(ROLES)} built-in roles ensured."
        ))
