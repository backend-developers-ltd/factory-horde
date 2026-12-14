"""Short pages of our own that Django serves outside the web client, such as a link that leads nowhere."""

from html import escape


def notice_page(title: str, text: str) -> str:
    """A page with a heading, a sentence and a link to the home page."""
    return (
        '<!DOCTYPE html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title>"
        '<body style="font-family: system-ui, sans-serif; max-width: 32rem; margin: 15vh auto; padding: 0 24px">'
        f'<h1>{escape(title)}</h1><p>{escape(text)}</p><p><a href="/">Go to FactoryHorde</a></p>'
    )
