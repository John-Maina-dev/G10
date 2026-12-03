"""Template context processors exposing cached System Settings, branding, and group metadata."""

from django.conf import settings
from django.templatetags.static import static


def group_context(request):
    """Inject live cached SystemSetting values, branding URLs, and currency constants into templates."""
    sys_cfg = None
    try:
        from core.system_settings_services import get_system_settings

        sys_cfg = get_system_settings()
    except Exception:
        sys_cfg = None

    default_logo_url = static("img/g10-logo.svg")
    default_favicon_url = static("img/favicon.svg")

    if sys_cfg is not None:
        logo_url = sys_cfg.logo.url if getattr(sys_cfg, "logo", None) and sys_cfg.logo.name else default_logo_url
        favicon_url = (
            sys_cfg.favicon.url
            if getattr(sys_cfg, "favicon", None) and sys_cfg.favicon.name
            else default_favicon_url
        )
        login_bg_url = (
            sys_cfg.login_background.url
            if getattr(sys_cfg, "login_background", None) and sys_cfg.login_background.name
            else ""
        )
        group_name = sys_cfg.group_name or settings.GROUP_NAME
        group_location = sys_cfg.location_display or settings.GROUP_LOCATION
        formation_date = (
            sys_cfg.date_of_formation.strftime("%d %B %Y")
            if sys_cfg.date_of_formation
            else settings.GROUP_FORMATION_DATE
        )
        currency_code = sys_cfg.currency_code or settings.CURRENCY_CODE
        currency_symbol = sys_cfg.currency_symbol or settings.CURRENCY_SYMBOL
        default_theme_mode = sys_cfg.default_theme or "auto"
        default_theme_attr = "dark" if default_theme_mode == "dark" else "light"
    else:
        logo_url = default_logo_url
        favicon_url = default_favicon_url
        login_bg_url = ""
        group_name = settings.GROUP_NAME
        group_location = settings.GROUP_LOCATION
        formation_date = settings.GROUP_FORMATION_DATE
        currency_code = settings.CURRENCY_CODE
        currency_symbol = settings.CURRENCY_SYMBOL
        default_theme_mode = "auto"
        default_theme_attr = "light"

    return {
        "SYS": sys_cfg,
        "SYS_LOGO_URL": logo_url,
        "SYS_FAVICON_URL": favicon_url,
        "SYS_LOGIN_BG_URL": login_bg_url,
        "SYS_DEFAULT_THEME_MODE": default_theme_mode,
        "SYS_DEFAULT_THEME_ATTR": default_theme_attr,
        "GROUP_NAME": group_name,
        "GROUP_LOCATION": group_location,
        "GROUP_FORMATION_DATE": formation_date,
        "CURRENCY_CODE": currency_code,
        "CURRENCY_SYMBOL": currency_symbol,
    }

