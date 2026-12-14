"""Short pages of our own that Django serves outside the web client, such as a link that leads nowhere."""

from html import escape

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body {{ margin: 0; min-height: 100vh; display: grid; place-content: center; padding: 24px; box-sizing: border-box;
  background: #f4f1ec; color: #1a1a1a; line-height: 1.5;
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; }}
main {{ max-width: 32rem; }}
h1 {{ margin: 0 0 12px; font-size: 28px; line-height: 1.2; }}
p {{ margin: 0 0 16px; font-size: 17px; }}
a {{ color: #1a1a1a; font-weight: 600; }}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
<p>{text}</p>
<p><a href="/">Go to FactoryHorde</a></p>
</main>
</body>
</html>
"""


def notice_page(title: str, text: str) -> str:
    """A page with a heading, a sentence and a link to the home page."""
    return _PAGE.format(title=escape(title), text=escape(text))
