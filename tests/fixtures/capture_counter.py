from pathlib import Path


def run(page, context, output_dir):
    page.goto((Path(__file__).parent / "counter.html").resolve().as_uri())
    page.get_by_role("button", name="Increment").wait_for()
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Increment").click()
    page.locator("#count").filter(has_text="1").wait_for()
    page.wait_for_timeout(800)
