"""Capture the team-session generation at authentication, not on later navigation."""
def set_platform_session_epoch(sender, request, user, **kwargs):
    if request is None or not getattr(user, "is_staff", False) or user.is_superuser:
        return
    from .models import PlatformTeamAccess
    epoch = PlatformTeamAccess.objects.filter(user=user, enabled=True).values_list("session_epoch", flat=True).first()
    if epoch is not None:
        request.session["platform_team_epoch"] = epoch
