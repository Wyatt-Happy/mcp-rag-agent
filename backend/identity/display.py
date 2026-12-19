"""The one name shown for a person anywhere in the product."""


def user_label(user):
    """Display name when one is set, otherwise the login name (never a numbered placeholder)."""
    return user.get_full_name().strip() or user.get_username()
