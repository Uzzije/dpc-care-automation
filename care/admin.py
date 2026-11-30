from django.contrib import admin

from .models import AuditLog, Estimate, InboundMessage, OutreachEvent, Patient, Practice, Price, Provider, Request, Service, StaffProfile, Task


@admin.register(Practice)
class PracticeAdmin(admin.ModelAdmin):
    list_display = ["name", "physician_name", "phone", "fax"]


@admin.register(StaffProfile)
class StaffProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "practice"]


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "category"]
    search_fields = ["name", "code", "keywords"]
    list_filter = ["category"]


@admin.register(Provider)
class ProviderAdmin(admin.ModelAdmin):
    list_display = ["name", "kind", "borough", "scheduling_phone", "fax", "email"]
    list_filter = ["kind", "borough"]
    search_fields = ["name", "ccn"]


@admin.register(Price)
class PriceAdmin(admin.ModelAdmin):
    list_display = ["service", "provider", "amount", "source", "practice", "looks_unusual", "as_of"]
    list_filter = ["source", "looks_unusual", "service__category"]
    search_fields = ["provider__name", "service__name", "service__code"]


class EventInline(admin.TabularInline):
    model = OutreachEvent
    extra = 0


class TaskInline(admin.TabularInline):
    model = Task
    extra = 0


@admin.register(Request)
class RequestAdmin(admin.ModelAdmin):
    list_display = ["pk", "service", "patient", "practice", "status", "quoted_amount", "updated_at"]
    list_filter = ["status", "practice"]
    inlines = [TaskInline, EventInline]


@admin.register(Patient)
class PatientAdmin(admin.ModelAdmin):
    list_display = ["last_name", "first_name", "practice"]
    search_fields = ["last_name", "first_name"]


@admin.register(Estimate)
class EstimateAdmin(admin.ModelAdmin):
    list_display = ["request", "amount", "appointment_at", "in_writing", "received_at"]


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ["at", "user", "method", "path", "status_code"]
    list_filter = ["method"]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(InboundMessage)
class InboundMessageAdmin(admin.ModelAdmin):
    list_display = ["received_at", "channel", "sender", "subject", "request", "matched_by"]
    list_filter = ["channel", "matched_by"]
    search_fields = ["sender", "subject", "body"]
