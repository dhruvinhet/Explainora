"""Rasterize animation frames in a separate process.

Usage: python frame_raster.py MANIFEST WIDTH HEIGHT
MANIFEST holds one "svg_path<TAB>png_path" pair per line.

cairosvg parses in Python, so rasterizing frames in threads is bound by the
GIL. animated_scene runs several of these small workers per scene so 24 fps
animation renders in parallel on every core. Plain subprocesses (not
multiprocessing) never fork the multithreaded web process and never
re-import its main module.
"""

import sys


def main(argv) -> int:
    manifest, width, height = argv[0], int(argv[1]), int(argv[2])
    import cairosvg

    with open(manifest, encoding="utf-8") as handle:
        for line in handle:
            svg_path, _, png_path = line.rstrip("\n").partition("\t")
            if svg_path and png_path:
                cairosvg.svg2png(url=svg_path, write_to=png_path,
                                 output_width=width, output_height=height)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
