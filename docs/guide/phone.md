# On your phone

The page **Phone** of the window lets you go through the groups on your phone, on the sofa. Turn it
on, scan the QR code with the phone's camera (or type the address and the code), and mark files to
keep or to remove. Nothing is installed on the phone, and nothing goes through the internet.

![The Phone page on the PC: a QR code, an example address and a code to type](../images/phone-on-the-pc.png)

<!-- A picture of the page on the phone goes here: docs/images/phone-page.png.
     Make it with: python packaging/screenshots.py --work FOLDER --serve-phone 600 -->

- **The phone only decides.** Files move when you choose "Apply decisions…" on the PC, after you have
  seen the preview. The phone cannot do that, nor search, change settings or read anything but the
  groups. It gets reduced pictures without place, date or camera, never the files.
- **Off until you turn it on,** and off again when you close the window or after an hour without use.
  A code connects one phone, for five minutes. "Disconnect" on the PC ends it at once.
- **Use it at home, or on the hotspot of your PC, not in a public Wi-Fi.** The connection is not
  encrypted: somebody in the same network who knows how could see the pictures you look at.
- Sounds can be compared on the PC only.

Windows may ask once whether MediaSift (from source: Python) may be reached in private networks. The
phone needs that; public networks can stay off.
