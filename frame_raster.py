"""Rasterize animation frames in a separate process.

Usage: python frame_raster.py MANIFEST WIDTH HEIGHT
MANIFEST holds one "svg_path<TAB>png_path[<TAB>media_json]" row per frame.

cairosvg parses in Python, so rasterizing frames in threads is bound by the
GIL. animated_scene runs several of these small workers per scene so 24 fps
animation renders in parallel on every core. Plain subprocesses (not
multiprocessing) never fork the multithreaded web process and never
re-import its main module.

A row with media JSON is a scene with a real picture: the picture (a Ken
Burns crop of a photo/diagram, or one frame of a Lottie animation) is drawn
into its box first and the SVG layer, which has a transparent hole there and
carries the callouts, is composited on top. Consecutive rows usually share
one SVG file, whose raster is reused.
"""

import json
import sys

PAGE = (241, 245, 249, 255)   # the scene wash around mid-height


def _crop(spec, w, h):
    """Source rectangle of a Ken Burns zoom about the focus point."""
    z = float(spec.get("z") or 1.0)
    if z <= 1.0 or not spec.get("c"):
        return (0.0, 0.0, float(w), float(h))
    bx, by, bw, bh = spec["box"]
    tx, ty, s = spec.get("layout") or (0.0, 0.0, 1.0)
    # the focus is in layout units; the box is already on the canvas
    fx = (tx + float(spec["c"][0]) * s - bx) / bw
    fy = (ty + float(spec["c"][1]) * s - by) / bh
    fx, fy = min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy))
    x0 = fx * w * (1.0 - 1.0 / z)
    y0 = fy * h * (1.0 - 1.0 / z)
    return (x0, y0, x0 + w / z, y0 + h / z)


class _Media:
    def __init__(self):
        self.images = {}
        self.lotties = {}
        self.drawings = {}

    def _drawing(self, spec):
        """A drawn illustration with its parts drawn in so far.

        Layers are composited in document order (so overlaps stay right);
        a part being drawn in fades up and settles from 14 px below.
        """
        from PIL import Image
        reveal = list(spec.get("reveal") or [])
        progress = list(spec.get("r") or [])
        key = (spec["path"], tuple(progress))
        cached = self.drawings.get(key)
        if cached is not None:
            return cached
        layers = []
        for layer in spec.get("layers") or []:
            img = self.images.get(layer["path"])
            if img is None:
                img = self.images[layer["path"]] = Image.open(layer["path"]).convert("RGBA")
            layers.append((layer["part"], img))
        size = layers[0][1].size if layers else (1, 1)
        canvas = Image.new("RGBA", size, (255, 255, 255, 255))
        for part, img in layers:
            a = 1.0
            if part in reveal:
                rank = reveal.index(part)
                a = float(progress[rank]) if rank < len(progress) else 1.0
            if a <= 0.01:
                continue
            if a < 0.999:
                faded = img.copy()
                faded.putalpha(faded.getchannel("A").point(lambda v, a=a: int(v * a)))
                shifted = Image.new("RGBA", size, (0, 0, 0, 0))
                shifted.paste(faded, (0, int(round((1.0 - a) * 14))))
                canvas.alpha_composite(shifted)
            else:
                canvas.alpha_composite(img)
        if len(self.drawings) > 64:
            self.drawings.clear()
        self.drawings[key] = canvas
        return canvas

    def layer(self, spec, width, height):
        from PIL import Image, ImageDraw
        cw, chh = spec.get("canvas", [width, height])
        sx, sy = width / float(cw), height / float(chh)
        bx, by, bw, bh = spec["box"]
        box = (int(round(bx * sx)), int(round(by * sy)), int(round((bx + bw) * sx)), int(round((by + bh) * sy)))
        size = (max(1, box[2] - box[0]), max(1, box[3] - box[1]))
        if spec["kind"] == "lottie":
            anim = self.lotties.get(spec["path"])
            if anim is None:
                from rlottie_python import LottieAnimation
                anim = self.lotties[spec["path"]] = LottieAnimation.from_file(spec["path"])
            picture = Image.new("RGBA", size, (255, 255, 255, 255))
            crop = spec.get("crop")
            if crop:
                fw = max(1, int(round(size[0] / (crop[2] - crop[0]))))
                fh = max(1, int(round(size[1] / (crop[3] - crop[1]))))
                full = anim.render_pillow_frame(frame_num=int(spec.get("f", 0)), width=fw, height=fh)
                x0, y0 = int(round(crop[0] * fw)), int(round(crop[1] * fh))
                frame = full.crop((x0, y0, x0 + size[0], y0 + size[1]))
            else:
                frame = anim.render_pillow_frame(frame_num=int(spec.get("f", 0)), width=size[0], height=size[1])
            picture.alpha_composite(frame.convert("RGBA"))
        elif spec["kind"] == "drawing":
            source = self._drawing(spec)
            picture = source.resize(size, Image.BICUBIC, box=_crop(spec, *source.size)).convert("RGBA")
        else:
            source = self.images.get(spec["path"])
            if source is None:
                source = self.images[spec["path"]] = Image.open(spec["path"]).convert("RGB")
            picture = source.resize(size, Image.BICUBIC, box=_crop(spec, *source.size)).convert("RGBA")
        opacity = float(spec.get("o", 1.0))
        if opacity < 0.999:
            # before it fades in, the picture's box reads as the page, not a white card
            page = Image.new("RGBA", size, PAGE)
            picture = Image.blend(page, picture, max(0.0, opacity))
        base = Image.new("RGBA", (width, height), (255, 255, 255, 255))
        mask = Image.new("L", size, 0)
        radius = int(round(float(spec.get("radius", 0.0)) * sx))
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
        base.paste(picture, box[:2], mask)
        return base


def _svg_image(svg_path, width, height):
    """Rasterize an SVG straight into a Pillow RGBA image.

    The old path had cairo compress the raster to PNG (zlib, its slowest step
    here) only for Pillow to decompress it again. Reading cairo's pixel buffer
    directly gives the same picture (un-premultiplied alpha may round 1/255
    differently on anti-aliased edges) in well under half the time.
    """
    from PIL import Image
    from cairosvg.parser import Tree
    from cairosvg.surface import PNGSurface

    surface = PNGSurface(Tree(url=svg_path), None, 96, output_width=width, output_height=height)
    try:
        raster = surface.cairo
        raster.flush()
        # cairo ARGB32 is native-endian premultiplied: B,G,R,A bytes here.
        mode = "BGRa" if sys.byteorder == "little" else "aRGB"
        return Image.frombuffer(
            "RGBA", (raster.get_width(), raster.get_height()),
            bytes(raster.get_data()), "raw", mode, raster.get_stride(), 1,
        )
    finally:
        surface.finish()


def main(argv) -> int:
    manifest, width, height = argv[0], int(argv[1]), int(argv[2])

    media = None
    last_svg, last_layer = None, None
    with open(manifest, encoding="utf-8") as handle:
        for line in handle:
            svg_path, png_path, spec = (line.rstrip("\n").split("\t") + ["", ""])[:3]
            if not (svg_path and png_path):
                continue
            if not spec:
                _svg_image(svg_path, width, height).save(png_path, compress_level=1)
                continue
            media = media or _Media()
            if svg_path != last_svg:
                last_layer = _svg_image(svg_path, width, height)
                last_svg = svg_path
            frame = media.layer(json.loads(spec), width, height)
            frame.alpha_composite(last_layer)
            frame.convert("RGB").save(png_path, compress_level=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
