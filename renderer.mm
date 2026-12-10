// SPDX-License-Identifier: MIT
// Uses private selectors and an outline-container ABI from the installed PencilKit.
// See ACKNOWLEDGMENTS.md and README.md before changing compatibility claims.
#import <Foundation/Foundation.h>
#import <AppKit/AppKit.h>
#import <PencilKit/PencilKit.h>
#import <CoreGraphics/CoreGraphics.h>
#include <vector>
#include <cstdint>
#include <utility>
#include <cmath>
#include <climits>
struct OutlinePoint {int64_t x,y; double auxiliary;};
using Outlines=std::vector<std::vector<OutlinePoint>>;
struct Ellipse {CGRect frame; double r,g,b,a,width;};
@interface PKStroke (ReadOnlyOutline)
-(void*)newOutlinePaths;
-(BOOL)_isHidden;
@end
@interface PKInk (ReadOnlyBehavior)
-(id)behavior;
@end
@interface NSObject (ReadOnlyBehavior)
-(double)alphaForStroke:(PKStroke*)stroke;
@end
// Simplify outline polygons with a maximum 0.02 source-point deviation.
// This retains far more geometric detail than the original screen rendering.
struct SimplifyScratch {
 std::vector<uint8_t> keep;
 std::vector<std::pair<size_t,size_t>> stack;
};
static const std::vector<OutlinePoint>* simplify(const std::vector<OutlinePoint>&input,
                                                 SimplifyScratch&scratch,
                                                 std::vector<OutlinePoint>&out){
 size_t count=input.size();
 if(count<5)return &input;
 // Treat the polygon as closed without copying the input into a scratch vector.
 scratch.keep.assign(count+1,0);
 scratch.keep[0]=scratch.keep[count]=1;
 scratch.stack.clear();
 scratch.stack.push_back({0,count});
 auto pointAt=[&](size_t index)->const OutlinePoint&{return index==count?input[0]:input[index];};
 while(!scratch.stack.empty()){
  auto [a,b]=scratch.stack.back();scratch.stack.pop_back();if(b<=a+1)continue;
  const OutlinePoint&pa=pointAt(a);const OutlinePoint&pb=pointAt(b);
  double dx=pb.x-pa.x,dy=pb.y-pa.y,len2=dx*dx+dy*dy;
  double best=4.0;size_t index=0;
  for(size_t j=a+1;j<b;j++){
   const OutlinePoint&pj=pointAt(j);
   double x=pj.x-pa.x,y=pj.y-pa.y;
   // Keep the original projection arithmetic at the tolerance boundary.
   double t=len2?fmin(1.0,fmax(0.0,(x*dx+y*dy)/len2)):0;
   double ex=x-t*dx,ey=y-t*dy,d2=ex*ex+ey*ey;
   if(d2>best){best=d2;index=j;}
  }
  if(index){scratch.keep[index]=1;scratch.stack.push_back({a,index});scratch.stack.push_back({index,b});}
 }
 out.clear();out.reserve(count);
 for(size_t j=0;j<count;j++)if(scratch.keep[j])out.push_back(input[j]);
 return out.size()>2?&out:&input;
}
static size_t strokeOutline(PKStroke*s,CGPathRef&path,SimplifyScratch&scratch,
                            std::vector<OutlinePoint>&polygon){
 Outlines*paths=(Outlines*)[s newOutlinePaths];
 CGMutablePathRef p=CGPathCreateMutable();
 size_t vertices=0;
 for(const auto&rawPolygon:*paths){
  const std::vector<OutlinePoint>*kept=simplify(rawPolygon,scratch,polygon);
  if(kept->empty())continue;
  const auto&poly=*kept;
  CGPathMoveToPoint(p,nullptr,poly[0].x/100.0,poly[0].y/100.0);
  for(size_t k=1;k<poly.size();k++)CGPathAddLineToPoint(p,nullptr,poly[k].x/100.0,poly[k].y/100.0);
  CGPathCloseSubpath(p);vertices+=poly.size();
 }
 delete paths;path=p;return vertices;
}
struct VisibleStroke {PKStroke*stroke;CGRect bounds;};
struct PageRange {
 NSInteger visibleStart,visibleEnd;
 double xmin,xmax;
 std::vector<size_t> shapes,strokes;
};
int main(int argc,char**argv){@autoreleasepool{
 if(argc<4||argc>6){fprintf(stderr,"Usage: renderer DRAWING CANVAS_WIDTH OUTPUT_PDF [TITLE [SHAPES_JSON]]\n");return 2;}
 setbuf(stdout,nullptr);
 NSError*err=nil;
 PKDrawing*d=[[PKDrawing alloc]initWithData:[NSData dataWithContentsOfFile:@(argv[1])] error:&err];
 if(!d){NSLog(@"Decode failed %@",err);return 1;}
 if(![PKStroke instancesRespondToSelector:@selector(newOutlinePaths)]||![PKStroke instancesRespondToSelector:@selector(_isHidden)]){fprintf(stderr,"This PencilKit version is unsupported\n");return 1;}
 double paperWidth=atof(argv[2]);
 if(!(paperWidth>0&&paperWidth<100000)){fprintf(stderr,"Invalid canvas width\n");return 1;}
 NSArray<PKStroke*>*strokes=d.strokes;
 __block std::vector<Ellipse>shapes;
 if(argc==6){
  NSData*data=[NSData dataWithContentsOfFile:@(argv[5])];
  id items=data?[NSJSONSerialization JSONObjectWithData:data options:0 error:&err]:nil;
  if(![items isKindOfClass:[NSArray class]]){fprintf(stderr,"Invalid shapes JSON\n");return 1;}
  for(id item in items){
   if(![item isKindOfClass:[NSDictionary class]]||![item[@"kind"]isEqual:@"ellipse"]||
      ![item[@"frame"]isKindOfClass:[NSArray class]]||[item[@"frame"]count]!=4||
      ![item[@"stroke"]isKindOfClass:[NSArray class]]||[item[@"stroke"]count]!=4){fprintf(stderr,"Unsupported shape\n");return 1;}
   NSMutableArray*values=[NSMutableArray arrayWithArray:item[@"frame"]];
   [values addObjectsFromArray:item[@"stroke"]];
   [values addObject:item[@"width"]?:[NSNull null]];[values addObject:item[@"opacity"]?:[NSNull null]];
   for(id value in values)if(![value isKindOfClass:[NSNumber class]]||!std::isfinite([value doubleValue])){fprintf(stderr,"Invalid shape value\n");return 1;}
   double v[10];for(unsigned j=0;j<10;j++)v[j]=[values[j]doubleValue];
   if(v[2]<=0||v[3]<=0||v[8]<=0||v[4]<0||v[4]>1||v[5]<0||v[5]>1||v[6]<0||v[6]>1||v[7]<0||v[7]>1||v[9]<0||v[9]>1){fprintf(stderr,"Invalid shape geometry or appearance\n");return 1;}
   shapes.push_back({CGRectMake(v[0],v[1],v[2],v[3]),v[4],v[5],v[6],v[7]*v[9],v[8]});
  }
 }
 std::vector<CGRect>shapeBounds;
 for(const auto&shape:shapes)shapeBounds.push_back(CGRectInset(shape.frame,-shape.width/2,-shape.width/2));
 // Filter hidden strokes once and reuse both the stroke and its render bounds.
 __block std::vector<VisibleStroke>visible;visible.reserve(strokes.count);
 unsigned masked=0;
 for(PKStroke*s in strokes){
  if(s._isHidden)continue;
  visible.push_back({s,s.renderBounds});
  if(s.mask)masked++;
 }
 CGRect content=CGRectNull;
 for(const auto&entry:visible)content=CGRectUnion(content,entry.bounds);
 for(CGRect bounds:shapeBounds)content=CGRectUnion(content,bounds);
 double contentMinY=0,contentMaxY=0;
 if(!CGRectIsNull(content)){
  contentMinY=CGRectGetMinY(content);contentMaxY=CGRectGetMaxY(content);
  if(!std::isfinite(contentMinY)||!std::isfinite(contentMaxY)||
     contentMinY<-9.0e15||contentMaxY>9.0e15){
   fprintf(stderr,"Unsupported canvas coordinate range\n");return 1;
  }
 }
 NSInteger maxHeight=std::max<NSInteger>(100,(NSInteger)floor(720*paperWidth/540));
 // Keep the normal y=0 top padding unless content starts so far down that the
 // first page would be blank; negative content keeps signed page coordinates.
 const double firstCutFloor=maxHeight*.72;
 NSInteger top;
 if(CGRectIsNull(content))top=0;
 else if(contentMinY<0||contentMinY>firstCutFloor)top=(NSInteger)floor(contentMinY)-16;
 else top=0;
 NSInteger bottom=CGRectIsNull(content)?top+1:(NSInteger)ceil(contentMaxY)+3;
 if(bottom<=top)bottom=top+1;
 NSInteger spanHeight=bottom-top;
 if(spanHeight<=0||spanHeight>10000000){fprintf(stderr,"Unsupported canvas height\n");return 1;}
 // One in-place difference array replaces the separate delta/occupied pair.
 std::vector<int>occupied((size_t)spanHeight+1,0);
 auto markOccupied=[&](CGRect bounds){
  NSInteger a=(NSInteger)floor(CGRectGetMinY(bounds))-1;
  NSInteger b=(NSInteger)ceil(CGRectGetMaxY(bounds))+1;
  if(a<top)a=top;
  if(b>bottom)b=bottom;
  if(b>a){occupied[(size_t)(a-top)]++;occupied[(size_t)(b-top)]--;}
 };
 for(const auto&entry:visible)markOccupied(entry.bounds);
 for(CGRect bounds:shapeBounds)markOccupied(bounds);
 int active=0;
 for(size_t y=0;y<(size_t)spanHeight;y++){active+=occupied[y];occupied[y]=active;}
 auto occupiedAt=[&](NSInteger y)->int{return occupied[(size_t)(y-top)];};
 std::vector<NSInteger>cuts{top};
 while(bottom-cuts.back()>maxHeight){
  NSInteger start=cuts.back(),lo=start+(NSInteger)(maxHeight*.72),hi=start+maxHeight;
  if(hi>bottom-1)hi=bottom-1;
  if(lo>hi)lo=hi;
  NSInteger cut=-1,fallback=lo;double bestScore=-1e20;int least=INT_MAX;
  for(NSInteger y=lo;y<=hi;){
   int count=occupiedAt(y);
   if(count<least){least=count;fallback=y;}
   else if(count==least)fallback=y;
   if(count){y++;continue;}
   NSInteger startGap=y;while(y<=hi&&!occupiedAt(y))y++;
   NSInteger middle=(NSInteger)floor((startGap+y-1)/2.0);
   double score=2*(y-startGap)-.15*fabs(middle-(start+maxHeight*.96));
   if(score>bestScore){bestScore=score;cut=middle;}
  }
  if(cut<0)cut=fallback;
  if(cut<=start){fprintf(stderr,"Cannot paginate this canvas\n");return 1;}
  cuts.push_back(cut);
 }
 cuts.push_back(bottom);
 __block std::vector<PageRange>pages;pages.reserve(cuts.size()-1);
 for(size_t i=0;i+1<cuts.size();i++){
  NSInteger a=cuts[i],b=cuts[i+1];
  NSInteger visibleA=a,visibleB=b;
  if(a>top&&occupiedAt(a))visibleA=a-16;
  if(b<bottom&&occupiedAt(b))visibleB=b+16;
  visibleA=std::max(top,visibleA);
  visibleB=std::min(bottom,visibleB);
  pages.push_back({visibleA,visibleB,0,paperWidth,{},{}});
 }
 // Bucket visible strokes and ellipses into the pages they touch, preserving
 // source order within each page and recording per-page horizontal bounds.
 std::vector<NSInteger>lastPage(visible.size(),-1);
 for(size_t i=0;i<visible.size();i++){
  CGRect bounds=visible[i].bounds;
  double minY=CGRectGetMinY(bounds),maxY=CGRectGetMaxY(bounds);
  size_t lo=0,hi=pages.size();
  while(lo<hi){size_t mid=(lo+hi)/2;if(pages[mid].visibleEnd<minY)lo=mid+1;else hi=mid;}
  for(size_t p=lo;p<pages.size()&&pages[p].visibleStart<=maxY;p++){
   pages[p].strokes.push_back(i);
   pages[p].xmin=fmin(pages[p].xmin,CGRectGetMinX(bounds));
   pages[p].xmax=fmax(pages[p].xmax,CGRectGetMaxX(bounds));
   lastPage[i]=(NSInteger)p;
  }
 }
 for(size_t i=0;i<shapeBounds.size();i++){
  CGRect bounds=shapeBounds[i];
  double minY=CGRectGetMinY(bounds),maxY=CGRectGetMaxY(bounds);
  size_t lo=0,hi=pages.size();
  while(lo<hi){size_t mid=(lo+hi)/2;if(pages[mid].visibleEnd<minY)lo=mid+1;else hi=mid;}
  for(size_t p=lo;p<pages.size()&&pages[p].visibleStart<=maxY;p++){
   pages[p].shapes.push_back(i);
   pages[p].xmin=fmin(pages[p].xmin,CGRectGetMinX(bounds));
   pages[p].xmax=fmax(pages[p].xmax,CGRectGetMaxX(bounds));
  }
 }
 printf("Visible strokes %zu; erasure masks %u; ellipses %zu; pages %zu\n",visible.size(),masked,shapes.size(),pages.size());
 __block std::vector<uint8_t>covered(visible.size(),0),shapesCovered(shapes.size(),0);
 CGRect media=CGRectMake(0,0,612,792);
 CFURLRef url=(__bridge CFURLRef)[NSURL fileURLWithPath:@(argv[3])];
 NSDictionary*info=@{(__bridge NSString*)kCGPDFContextTitle:(argc>4?@(argv[4]):@"Apple Notes"),(__bridge NSString*)kCGPDFContextCreator:@"NotePress"};
 CGContextRef ctx=CGPDFContextCreateWithURL(url,&media,(__bridge CFDictionaryRef)info);
 if(!ctx)return 1;
 __block unsigned pageNumber=0;__block size_t allVertices=0;__block bool failed=false;
 NSColorSpace*sRGB=[NSColorSpace sRGBColorSpace];
 [[NSAppearance appearanceNamed:NSAppearanceNameAqua] performAsCurrentDrawingAppearance:^{
  SimplifyScratch scratch;
  std::vector<OutlinePoint>polygon;
  // Only strokes spanning multiple pages keep a path alive between pages.
  std::vector<CGPathRef>pathCache(visible.size(),nullptr);
  std::vector<size_t>pathVertices(visible.size(),0);
  for(size_t pageIndex=0;pageIndex<pages.size()&&!failed;pageIndex++){@autoreleasepool{
   PageRange&page=pages[pageIndex];
   double start=page.visibleStart,end=page.visibleEnd;
   double xmin=floor(page.xmin)-2,xmax=ceil(page.xmax)+2;
   double scale=fmin(540/(xmax-xmin),720/(end-start));
   CGPDFContextBeginPage(ctx,nullptr);
   CGContextSaveGState(ctx);
   CGContextTranslateCTM(ctx,36+(540-(xmax-xmin)*scale)/2,756);
   CGContextScaleCTM(ctx,scale,-scale);
   CGContextTranslateCTM(ctx,-xmin,-start);
   CGContextClipToRect(ctx,CGRectMake(xmin,start,xmax-xmin,end-start));
   size_t count=0,vertices=0;
   for(size_t i:page.shapes){
    const auto&shape=shapes[i];
    CGContextSetRGBStrokeColor(ctx,shape.r,shape.g,shape.b,shape.a);
    CGContextSetLineWidth(ctx,shape.width);CGContextStrokeEllipseInRect(ctx,shape.frame);
    shapesCovered[i]=1;
   }
   bool fillSet=false;CGFloat lastR=0,lastG=0,lastB=0,lastA=0;
   for(size_t i:page.strokes){
    const auto&entry=visible[i];
    PKStroke*s=entry.stroke;
    CGFloat r=0,g=0,b=0,colorAlpha=1;
    NSColor*color=[s.ink.color colorUsingColorSpace:sRGB];
    if(!color||[[color colorSpace]colorSpaceModel]!=NSColorSpaceModelRGB){
     fprintf(stderr,"ERROR: unsupported stroke color\n");
     failed=true;break;
    }
    [color getRed:&r green:&g blue:&b alpha:&colorAlpha];
    double alpha=fmin(1,fmax(0,[s.ink.behavior alphaForStroke:s]));
    bool cached=pathCache[i]!=nullptr||lastPage[i]>(NSInteger)pageIndex;
    CGPathRef path=nullptr;
    if(cached){
     if(!pathCache[i])pathVertices[i]=strokeOutline(s,pathCache[i],scratch,polygon);
     path=pathCache[i];vertices+=pathVertices[i];
    }else{
     vertices+=strokeOutline(s,path,scratch,polygon);
    }
    if(s.mask){
     CGContextSaveGState(ctx);
     CGAffineTransform transform=s.transform;
     CGPathRef mask=s.mask.CGPath;
     bool owned=false;
     if(!CGAffineTransformIsIdentity(transform)){
      mask=CGPathCreateCopyByTransformingPath(mask,&transform);owned=true;
     }
     CGContextAddPath(ctx,mask);CGContextEOClip(ctx);
     if(owned)CGPathRelease(mask);
     CGContextSetRGBFillColor(ctx,r,g,b,alpha);
     CGContextAddPath(ctx,path);CGContextEOFillPath(ctx);
     CGContextRestoreGState(ctx);
    }else{
     if(!fillSet||r!=lastR||g!=lastG||b!=lastB||alpha!=lastA){
      CGContextSetRGBFillColor(ctx,r,g,b,alpha);
      fillSet=true;lastR=r;lastG=g;lastB=b;lastA=alpha;
     }
     CGContextAddPath(ctx,path);CGContextEOFillPath(ctx);
    }
    if(cached){
     if(lastPage[i]==(NSInteger)pageIndex){CGPathRelease(pathCache[i]);pathCache[i]=nullptr;}
    }else CGPathRelease(path);
    covered[i]=1;count++;
   }
   CGContextRestoreGState(ctx);CGPDFContextEndPage(ctx);
   if(failed)break;
   printf("Page %u strokes %zu vertices %zu x %.0f..%.0f y %.2f..%.2f scale %.4f\n",++pageNumber,count,vertices,xmin,xmax,start,end,scale);
   allVertices+=vertices;
  }}
 }];
 CGPDFContextClose(ctx);CGContextRelease(ctx);
 if(failed)return 1;
 for(size_t i=0;i<visible.size();i++)if(!covered[i]){fprintf(stderr,"ERROR: uncovered stroke %zu\n",i);return 1;}
 for(size_t i=0;i<shapes.size();i++)if(!shapesCovered[i]){fprintf(stderr,"ERROR: uncovered ellipse %zu\n",i);return 1;}
 CGPDFDocumentRef result=CGPDFDocumentCreateWithURL(url);
 if(!result||CGPDFDocumentGetNumberOfPages(result)!=pageNumber){fprintf(stderr,"ERROR: PDF verification failed\n");return 1;}
 CGPDFDocumentRelease(result);
 printf("Verified %u pages, every visible stroke, and %zu ellipses; %zu vector vertices\n",pageNumber,shapes.size(),allVertices);
 return 0;
}}
