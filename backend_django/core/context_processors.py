from django.utils.functional import SimpleLazyObject

SECTIONS = {"mail": "mail", "photos": "photos", "files": "files", "search": "search", "backup": "backup",
            "space": "space", "settings": "settings", "dashboard": "settings", "health": "settings", "admin": "settings", "vault": "settings"}


def workspace(request):
    """`ws`: the side menu. Built only when a template uses it, and only for staff."""
    def build():
        from core.workspace import menu

        user = getattr(request, "user", None)
        if not (user and user.is_active and user.is_staff):
            return {}
        first = request.path.strip("/").split("/")[0]
        section = "photos" if request.path.startswith("/vault/gallery/") else SECTIONS.get(first, "" if first else "home")
        return menu(section, request.GET.get("folder", ""))

    return {"ws": SimpleLazyObject(build)}
