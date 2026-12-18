"""Generate the matching local placeholder with the same native toolkit as the shell."""

import struct
from pathlib import Path

import AppKit as A


def color(hexvalue):
    return A.NSColor.colorWithSRGBRed_green_blue_alpha_(
        *[int(hexvalue[i : i + 2], 16) / 255 for i in (0, 2, 4)], 1
    )


def render(size):
    bmp = A.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, A.NSDeviceRGBColorSpace, 0, 0
    )
    ctx = A.NSGraphicsContext.graphicsContextWithBitmapImageRep_(bmp)
    A.NSGraphicsContext.saveGraphicsState()
    A.NSGraphicsContext.setCurrentContext_(ctx)
    t = A.NSAffineTransform.transform()
    t.scaleBy_(size / 1024)
    t.concat()
    rect = A.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        ((91, 91), (842, 842)), 192, 192
    )
    A.NSGradient.alloc().initWithStartingColor_endingColor_(
        color("313343"), color("12131C")
    ).drawInBezierPath_angle_(rect, -72)
    for reverse, ink in [(False, "69E2C3"), (True, "B3A3FE")]:

        def pt(x, y, reverse=reverse):
            return (1024 - x, y) if reverse else (x, 1024 - y)

        p = A.NSBezierPath.bezierPath()
        p.moveToPoint_(pt(471, 602))
        p.lineToPoint_(pt(398, 675))
        p.curveToPoint_controlPoint1_controlPoint2_(pt(228, 505), pt(258, 795), pt(108, 638))
        p.lineToPoint_(pt(364, 369))
        p.curveToPoint_controlPoint1_controlPoint2_(pt(569, 369), pt(423, 310), pt(509, 309))
        p.lineToPoint_(pt(706, 506))
        p.setLineWidth_(76)
        p.setLineCapStyle_(1)
        color(ink).setStroke()
        p.stroke()
    A.NSGraphicsContext.restoreGraphicsState()
    return bytes(bmp.representationUsingType_properties_(A.NSBitmapImageFileTypePNG, {}))


icons = b""
for name, size in [
    ("icp4", 16),
    ("icp5", 32),
    ("icp6", 64),
    ("ic07", 128),
    ("ic08", 256),
    ("ic09", 512),
    ("ic10", 1024),
]:
    payload = render(size)
    icons += name.encode() + struct.pack(">I", len(payload) + 8) + payload
Path(__file__).with_name("AppIcon.icns").write_bytes(
    b"icns" + struct.pack(">I", len(icons) + 8) + icons
)
