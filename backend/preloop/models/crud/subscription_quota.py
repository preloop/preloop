"""Legacy per-login quota rows retained for downgrade during the transition."""

from preloop.models import models

from .base import CRUDBase


class CRUDSubscriptionQuota(CRUDBase[models.SubscriptionQuota]):
    """Access legacy readings retained for the rollback release."""


crud_subscription_quota = CRUDSubscriptionQuota(models.SubscriptionQuota)
