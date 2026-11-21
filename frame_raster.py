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

import io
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


def main(argv) -> int:
    manifest, width, height = argv[0], int(argv[1]), int(argv[2])
    import cairosvg

    media = None
    last_svg, last_layer = None, None
    with open(manifest, encoding="utf-8") as handle:
        for line in handle:
            svg_path, png_path, spec = (line.rstrip("\n").split("\t") + ["", ""])[:3]
            if not (svg_path and png_path):
                continue
            if not spec:
                cairosvg.svg2png(url=svg_path, write_to=png_path,
                                 output_width=width, output_height=height)
                continue
            from PIL import Image
            media = media or _Media()
            if svg_path != last_svg:
                png = cairosvg.svg2png(url=svg_path, output_width=width, output_height=height)
                last_layer = Image.open(io.BytesIO(png)).convert("RGBA")
                last_svg = svg_path
            frame = media.layer(json.loads(spec), width, height)
            frame.alpha_composite(last_layer)
            frame.convert("RGB").save(png_path, compress_level=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
