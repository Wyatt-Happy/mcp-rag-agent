"""独立模型版本、用途绑定与切换审计。"""
from django.conf import settings
from django.db import models


class ModelConfiguration(models.Model):
    label = models.CharField(max_length=100)
    purpose = models.CharField(max_length=32)
    configuration = models.JSONField()
    encrypted_api_key = models.BinaryField(default=bytes, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [('manage_modelconfiguration', 'Can configure and switch internal models')]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Model configuration is immutable; create a new version')
        return super().save(*args, **kwargs)


class ModelBinding(models.Model):
    purpose = models.CharField(max_length=32, unique=True)
    profile = models.ForeignKey(ModelConfiguration, null=True, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField(default=0)


class ModelAvailability(models.Model):
    """Verified admission of one immutable chat profile, independent of default."""
    profile = models.OneToOneField(ModelConfiguration, on_delete=models.PROTECT,
                                  related_name='availability')
    is_open = models.BooleanField(default=False)
    revision = models.PositiveBigIntegerField(default=0)
    verified_digest = models.CharField(max_length=64, blank=True, default='')
    verified_at = models.DateTimeField(null=True, blank=True)


class ModelDependencyInvalidation(models.Model):
    """Durable continuation for bounded cleanup after a configuration commit."""
    purpose = models.CharField(max_length=32)
    retired = models.JSONField()
    after_run_id = models.PositiveBigIntegerField(default=0)
    after_generation_id = models.PositiveBigIntegerField(default=0)
    after_upload_id = models.PositiveBigIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ModelConfigurationEvent(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    profile = models.ForeignKey(ModelConfiguration, null=True, on_delete=models.PROTECT)
    purpose = models.CharField(max_length=32)
    action = models.CharField(max_length=20)
    revision = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Model configuration audit is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Model configuration audit is immutable')
