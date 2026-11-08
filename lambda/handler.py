import os

# Edit the list below, then run `cdk deploy -c env=<yourname>` to publish your change.
CONTRIBUTORS = [
    "Filip",
    "Dimitar",
    "Andrej"
]

PAGE = """<!doctype html>
<html>
  <head>
    <meta charset="utf-8">
    <title>Hello World</title>
    <style>
      body {{ font-family: system-ui, sans-serif; max-width: 40rem; margin: 4rem auto; padding: 0 1rem; }}
    </style>
  </head>
  <body>
    <h1>Hello world!</h1>
    <p>Environment: <strong>{env}</strong> &middot; served by AWS Lambda in eu-north-1.</p>
    <h2>Deployed by</h2>
    <ul>
{items}
    </ul>
  </body>
</html>
"""


def handler(event, context):
    items = "\n".join(f"      <li>{name}</li>" for name in CONTRIBUTORS)
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "text/html; charset=utf-8"},
        "body": PAGE.format(items=items, env=os.environ.get("ENV_NAME", "unknown")),
    }
