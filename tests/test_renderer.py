# SPDX-License-Identifier: MIT
"""Synthetic PencilKit fixtures for the native renderer. No personal notes are used."""
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'export_notes.py'
spec = importlib.util.spec_from_file_location('notes_pdf_export', MODULE)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)

# Compiled as a tiny .app bundle: PencilKit refuses to build a PKDrawing from
# programmatic strokes unless the process has a bundle identifier.
GENERATOR = r'''
#import <Foundation/Foundation.h>
#import <AppKit/AppKit.h>
#import <PencilKit/PencilKit.h>
int main(int argc,char**argv){@autoreleasepool{
 if(argc!=3){fprintf(stderr,"usage: fixture SPEC OUT\n");return 2;}
 NSData*data=[NSData dataWithContentsOfFile:@(argv[1])];
 NSError*err=nil;
 id spec=[NSJSONSerialization JSONObjectWithData:data options:0 error:&err];
 if(![spec isKindOfClass:[NSDictionary class]]){fprintf(stderr,"bad spec\n");return 1;}
 NSMutableArray*strokes=[NSMutableArray array];
 NSDate*creation=[NSDate dateWithTimeIntervalSince1970:0];
 for(NSDictionary*item in spec[@"strokes"]){
  NSString*inkName=item[@"ink"]?:@"pen";
  PKInkType type=PKInkTypePen;
  if([inkName isEqual:@"pencil"])type=PKInkTypePencil;
  else if([inkName isEqual:@"marker"])type=PKInkTypeMarker;
  NSArray*c=item[@"color"]?:@[@0,@0,@0,@1];
  NSColor*color=[NSColor colorWithSRGBRed:[c[0]doubleValue] green:[c[1]doubleValue]
                                       blue:[c[2]doubleValue] alpha:[c[3]doubleValue]];
  PKInk*ink=[[PKInk alloc]initWithInkType:type color:color];
  NSArray*size=item[@"size"]?:@[@4,@4];
  CGFloat w=[size[0]doubleValue],h=[size[1]doubleValue];
  NSMutableArray*points=[NSMutableArray array];
  NSArray*coords=item[@"points"];
  for(NSUInteger i=0;i<coords.count;i++){
   NSArray*pair=coords[i];
   PKStrokePoint*point=[[PKStrokePoint alloc]initWithLocation:CGPointMake([pair[0]doubleValue],[pair[1]doubleValue])
     timeOffset:(NSTimeInterval)i*0.01 size:CGSizeMake(w,h) opacity:1 force:1 azimuth:0 altitude:M_PI/2];
   [points addObject:point];
  }
  if(points.count<2){fprintf(stderr,"stroke needs two points\n");return 1;}
  PKStrokePath*path=[[PKStrokePath alloc]initWithControlPoints:points creationDate:creation];
  CGAffineTransform transform=CGAffineTransformIdentity;
  if(item[@"transform"]){
   NSArray*t=item[@"transform"];
   transform=CGAffineTransformMake([t[0]doubleValue],[t[1]doubleValue],[t[2]doubleValue],
                                   [t[3]doubleValue],[t[4]doubleValue],[t[5]doubleValue]);
  }
  NSBezierPath*mask=nil;
  if(item[@"mask"]){
   NSArray*m=item[@"mask"];
   mask=[NSBezierPath bezierPathWithRect:CGRectMake([m[0]doubleValue],[m[1]doubleValue],
                                                   [m[2]doubleValue],[m[3]doubleValue])];
  }
  [strokes addObject:[[PKStroke alloc]initWithInk:ink strokePath:path transform:transform mask:mask]];
 }
 PKDrawing*drawing=[[PKDrawing alloc]initWithStrokes:strokes];
 NSData*out=[drawing dataRepresentation];
 if(![out writeToFile:@(argv[2]) atomically:YES]){fprintf(stderr,"write failed\n");return 1;}
 return 0;
}}
'''


def pdf_content(data):
    """Concatenate every zlib-compressed content stream (skip ICC profiles)."""
    parts = []
    for stream in re.findall(rb'stream\r?\n(.*?)\r?\nendstream', data, re.DOTALL):
        try:
            parts.append(zlib.decompress(stream))
        except zlib.error:
            pass
    return b'\n'.join(parts)


def pdf_page_count(data):
    return len(re.findall(rb'/Type /Page\b', data))


@unittest.skipUnless(sys.platform == 'darwin', 'PencilKit requires macOS')
class RendererTests(unittest.TestCase):
    """Exercise renderer.mm with drawings built through public PencilKit APIs."""

    @classmethod
    def setUpClass(cls):
        cls.bundle = tempfile.TemporaryDirectory(prefix='notepress-pencilkit-')
        bundle = Path(cls.bundle.name) / 'Fixture.app'
        (bundle / 'Contents/MacOS').mkdir(parents=True)
        (bundle / 'Contents/Info.plist').write_text('''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>fixture</string>
<key>CFBundleIdentifier</key><string>local.notepress.fixture</string>
<key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
''')
        source = Path(cls.bundle.name) / 'fixture.mm'
        source.write_text(GENERATOR)
        cls.fixture = bundle / 'Contents/MacOS/fixture'
        subprocess.run(['xcrun', 'clang++', '-std=c++17', '-fobjc-arc',
                        '-framework', 'Foundation', '-framework', 'AppKit',
                        '-framework', 'PencilKit', str(source), '-o', str(cls.fixture)],
                       check=True, capture_output=True, text=True)
        cls.renderer = exporter.renderer()

    @classmethod
    def tearDownClass(cls):
        cls.bundle.cleanup()

    def render(self, strokes, width=540):
        with tempfile.TemporaryDirectory(prefix='notepress-render-') as temp:
            temp = Path(temp)
            spec = temp / 'fixture.json'
            drawing = temp / 'fixture.drawing'
            pdf = temp / 'fixture.pdf'
            spec.write_text(json.dumps({'strokes': strokes}))
            subprocess.run([str(self.fixture), str(spec), str(drawing)],
                           check=True, capture_output=True, text=True)
            result = subprocess.run([str(self.renderer), str(drawing), str(width), str(pdf)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            return result.stdout, pdf.read_bytes()

    def page_lines(self, output):
        pattern = (r'^Page (\d+) strokes (\d+) vertices (\d+) x (-?[\d.]+)\.\.(-?[\d.]+) '
                   r'y (-?[\d.]+)\.\.(-?[\d.]+) scale ([\d.]+)$')
        lines = []
        for line in output.splitlines():
            match = re.match(pattern, line)
            if match:
                lines.append([float(value) for value in match.groups()])
        return lines

    def test_stroke_renders_as_vector_ink_with_normal_top_padding(self):
        output, data = self.render([{
            'points': [[50, 100], [100, 120], [150, 140], [200, 160]],
            'size': [6, 6], 'color': [1, 0, 0, 1],
        }])
        self.assertIn('Visible strokes 1; erasure masks 0; ellipses 0; pages 1', output)
        self.assertIn('Verified 1 pages, every visible stroke, and 0 ellipses', output)
        pages = self.page_lines(output)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0][1], 1)       # one stroke
        self.assertEqual(pages[0][5], 0.0)     # normal y=0 top padding
        self.assertEqual(pdf_page_count(data), 1)
        content = pdf_content(data)
        self.assertIn(b'1 0 0 sc', content)    # converted red ink
        self.assertIn(b'f*', content)          # even-odd filled outline
        self.assertIn(b' l ', content)
        self.assertNotIn(b'/Subtype /Image', data)

    def test_masked_stroke_is_clipped_and_still_filled(self):
        output, data = self.render([{
            'points': [[50, 100], [100, 120], [150, 140], [200, 160]],
            'size': [20, 20], 'color': [0, 0, 0, 1], 'mask': [0, 100, 120, 80],
        }])
        self.assertIn('Visible strokes 1; erasure masks 1; ellipses 0; pages 1', output)
        self.assertIn('Verified 1 pages, every visible stroke, and 0 ellipses', output)
        content = pdf_content(data)
        self.assertIn(b' re W n', content)     # clipping rectangle from the mask
        self.assertIn(b'f*', content)          # ink is still painted

    def test_cross_page_stroke_overlaps_page_cuts(self):
        points = [[50, 100 + index * 100] for index in range(20)]
        output, data = self.render([{'points': points, 'size': [8, 8], 'color': [0, 0, 0, 1]}])
        pages = self.page_lines(output)
        self.assertGreaterEqual(len(pages), 2)
        for page in pages:
            self.assertEqual(page[1], 1)       # the tall stroke appears on each page
        for previous, following in zip(pages, pages[1:]):
            self.assertLess(following[5], previous[6])  # 16-unit overlap preserved
        self.assertEqual(pdf_page_count(data), len(pages))
        self.assertIn('Verified %d pages, every visible stroke' % len(pages), output)

    def test_negative_y_stroke_is_rendered_with_signed_page_bounds(self):
        output, data = self.render([{
            'points': [[50, -80], [100, -70], [150, -60], [200, -50]],
            'size': [6, 6], 'color': [0, 0, 1, 1],
        }])
        self.assertIn('Verified 1 pages, every visible stroke, and 0 ellipses', output)
        page = self.page_lines(output)[0]
        self.assertLess(page[5], 0)            # page starts above zero
        self.assertEqual(pdf_page_count(data), 1)
        self.assertIn(b'f*', pdf_content(data))

    def test_first_visible_content_starts_the_first_page(self):
        output, data = self.render([{
            'points': [[50, 1800], [100, 1820], [150, 1840], [200, 1860]],
            'size': [6, 6], 'color': [0, 0, 0, 1],
        }])
        self.assertIn('Verified 1 pages, every visible stroke, and 0 ellipses', output)
        page = self.page_lines(output)[0]
        self.assertGreaterEqual(page[5], 1700)
        self.assertLess(page[5], 1800)
        self.assertEqual(pdf_page_count(data), 1)
        self.assertIn(b'f*', pdf_content(data))


if __name__ == '__main__':
    unittest.main()
