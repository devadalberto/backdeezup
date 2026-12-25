"""Addresses that only a button may open, because pressing it changes something."""
from functools import wraps

from django.contrib import messages
from django.shortcuts import redirect
from django.views.decorators.http import require_POST


def button_only(back):
    """Run the view for a button press. Opened as a page (typed in, or loaded again after an error), it does nothing
    and goes to `back`: the name of a page, or a function of the request and the view's arguments that gives an address.
    """
    def decorate(view):
        press = require_POST(view)

        @wraps(view)
        def opened(request, *args, **kwargs):
            if request.method not in ("GET", "HEAD"):
                return press(request, *args, **kwargs)
            messages.warning(request, "That address only works from its button. Check here whether it went through, "
                                      "and press the button again if it didn't.")
            return redirect(back(request, *args, **kwargs) if callable(back) else back)
        return opened
    return decorate
