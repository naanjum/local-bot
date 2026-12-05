import Cocoa
let size: CGFloat = 1024
let img = NSImage(size: NSSize(width: size, height: size))
img.lockFocus()
let ctx = NSGraphicsContext.current!.cgContext
let rect = CGRect(x: 40, y: 40, width: size - 80, height: size - 80)
NSColor(red: 0.01, green: 0.05, blue: 0.09, alpha: 1).setFill()
NSBezierPath(roundedRect: rect, xRadius: 220, yRadius: 220).fill()
let cyan = NSColor(red: 0.13, green: 0.83, blue: 0.93, alpha: 1)
cyan.setStroke()
for (r, w, a) in [(380.0, 10.0, 0.5), (310.0, 16.0, 0.8), (230.0, 8.0, 0.6)] {
    let p = NSBezierPath(ovalIn: CGRect(x: size/2 - r, y: size/2 - r, width: 2*r, height: 2*r))
    p.lineWidth = w; cyan.withAlphaComponent(a).setStroke(); p.stroke()
}
let tri = NSBezierPath()
tri.move(to: CGPoint(x: size/2, y: size/2 + 190)); tri.line(to: CGPoint(x: size/2 + 165, y: size/2 - 95))
tri.line(to: CGPoint(x: size/2 - 165, y: size/2 - 95)); tri.close()
tri.lineWidth = 14; cyan.setStroke(); tri.stroke()
ctx.setShadow(offset: .zero, blur: 60, color: cyan.cgColor)
cyan.setFill(); NSBezierPath(ovalIn: CGRect(x: size/2 - 70, y: size/2 - 70, width: 140, height: 140)).fill()
img.unlockFocus()
let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
