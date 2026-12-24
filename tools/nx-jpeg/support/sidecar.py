"""NX Studio sidecar protocol, adapted from Gerry Needham (MIT); see LICENSE.matcher.txt."""
import base64
from xml.sax.saxutils import escape

def nksc(np3):
    s = base64.b64encode(np3).decode()
    lines = [s[i:i + 60] for i in range(0, len(s), 60)]
    blob = "\n".join(lines) + "\n"
    user = ('<userData><filter id="nikon::PictureControl"><active>true</active><parameters><Export>'
            f'<ExportData>{blob}</ExportData><ExportDataSize>{len(s) + len(lines)}</ExportDataSize></Export>'
            '<SelectedPictureControl>0</SelectedPictureControl><AutoContrast>255</AutoContrast><AutoSaturation>255</AutoSaturation>'
            '<SelectedPictureControlVersion2>0</SelectedPictureControlVersion2><SavedPicConProcess>0</SavedPicConProcess>'
            '<PictureControl>16</PictureControl></parameters></filter></userData>')
    esc = escape(user).replace("\n", "&#xA;")
    return f'''<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 5.5.0">
   <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
      <rdf:Description rdf:about="" xmlns:sdc="http://ns.nikon.com/sdc/1.0/" xmlns:ast="http://ns.nikon.com/asteroid/1.0/" xmlns:astype="http://ns.nikon.com/asteroid/Types/1.0/" xmlns:nine="http://ns.nikon.com/nine/1.0/">
         <sdc:about>nikon sidecar/1.0</sdc:about>
         <sdc:version>1.1.0</sdc:version>
         <sdc:appversion>1.10 M</sdc:appversion>
         <sdc:appname>NX Studio</sdc:appname>
         <ast:about>core-asteroid-tags</ast:about>
         <ast:version>11.0.0.3000</ast:version>
         <nine:about>nine-tags</nine:about>
         <nine:version>2.0.0</nine:version>
         <nine:NineEdits>{esc}</nine:NineEdits>
      </rdf:Description>
   </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''


