import os
import tempfile
from io import BytesIO

# PIL / imgbb optional so a missing dep can never crash the bot on import.
try:
    from PIL import Image
    import requests
    import imgbbpy
    _HAVE_DEPS = True
except Exception:
    _HAVE_DEPS = False


def create_image(skin_url):
    response = requests.get(skin_url)
    img_data = response.content

    image = Image.open(BytesIO(img_data)) # should be size 180x432

    background_image = Image.new('RGBA', (240, 492), color=(0,0,0,0))

    x_position = (background_image.width - image.width) // 2
    y_position = (background_image.height - image.height) // 2

    background_image.paste(image, (x_position, y_position))

    cropped_image = background_image.crop((0, 0, 240, 240))
    return cropped_image


def get_avatar_url(mc_name, imgbb_key=None):
    # Original behaviour: full body shot uploaded to imgbb.
    if _HAVE_DEPS and imgbb_key:
        try:
            skin_url = "https://mc-heads.net/body/" + mc_name
            img = create_image(skin_url)
            fd, path = tempfile.mkstemp(suffix='.png')  # unique: runs in worker threads
            os.close(fd)
            try:
                img.save(path)
                client = imgbbpy.SyncClient(imgbb_key)
                uploaded_image = client.upload(file=path, name=mc_name)
                return uploaded_image.url
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        except Exception:
            pass
    # Fallback only if PIL/imgbb is unavailable.
    return "https://mc-heads.net/body/{}".format(mc_name)
