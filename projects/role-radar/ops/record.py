"""Product acceptance test and screen capture of the deployed public application.
Run in GitHub Actions with Chromium and imageio-ffmpeg. No login or third-party navigation.
"""
from pathlib import Path
import tempfile
import subprocess
from playwright.sync_api import sync_playwright,expect
import imageio_ffmpeg

origin='https://role-radar.narendranath9.chatgpt.site/'
out=Path('tour')
out.mkdir(exist_ok=True)

with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
    browser=p.chromium.launch()
    size={'width':1280,'height':840}
    context=browser.new_context(viewport=size,record_video_dir=tmp,record_video_size=size,
                                timezone_id='America/Chicago',reduced_motion='reduce')
    page=context.new_page()
    page.goto(origin,wait_until='domcontentloaded')
    expect(page.locator('.role').first).to_be_visible(timeout=15000)
    expect(page.locator('#notice')).to_be_empty()
    vid=page.video
    page.screenshot(path=str(out/'radar.png'))
    # The dwell times allow a viewer to read each result in the demonstration.
    page.wait_for_timeout(3100)
    page.get_by_role('button',name='Data engineering').click()
    expect(page.locator('[data-key=data]')).to_have_attribute('aria-pressed','true')
    page.wait_for_timeout(2200)
    page.get_by_role('searchbox').press_sequentially('Kafka',delay=165)
    page.get_by_role('button',name='Search',exact=True).click()
    expect(page.locator('#reset')).to_be_visible()
    expect(page.locator('.role').first).to_be_visible()
    page.wait_for_timeout(3400)
    page.get_by_role('link',name='Model & costs').click()
    expect(page.locator('#estimate')).to_be_visible()
    page.wait_for_timeout(4400)
    page.locator('#price').focus()
    for _ in range(4):
        page.keyboard.press('ArrowRight')
        page.wait_for_timeout(330)
    expect(page.locator('#rate')).to_have_text('$0.06')
    page.wait_for_timeout(2000)
    page.get_by_role('link',name='System health').click()
    expect(page.locator('#health')).to_contain_text('HOLD')
    expect(page.locator('#health')).to_contain_text('READY')
    page.wait_for_timeout(4000)
    context.close()
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),'-loglevel','error','-i',str(vid.path()),
                    '-c:v','libx264','-pix_fmt','yuv420p','-crf','21','-movflags','+faststart',
                    '-y',str(out/'radar.mp4')],check=True)
    mobile=browser.new_page(viewport={'width':375,'height':812},is_mobile=True,has_touch=True)
    for route,selector in [('roles','.role'),('model','#estimate'),('health','#health h1')]:
        mobile.goto(origin+'#'+route)
        expect(mobile.locator(selector).first).to_be_visible()
        assert mobile.evaluate('document.documentElement.scrollWidth <= innerWidth')
        mobile.screenshot(path=str(out/(route+'-mobile.png')))
    browser.close()
    print('Desktop walkthrough and mobile layouts passed')

