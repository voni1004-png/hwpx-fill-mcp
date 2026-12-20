"""Synthetic KS X 6101 HWPX fixtures for unit, benchmark, defect, and security tests."""

from __future__ import annotations

import base64
import zipfile
from pathlib import Path

# Minimal valid 1x1 PNG and 1x1 JPEG bytes
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
TINY_JPG = bytes(
    [
        0xFF, 0xD8, 0xFF, 0xE0, 0x00, 0x10, 0x4A, 0x46, 0x49, 0x46, 0x00, 0x01,
        0x01, 0x00, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0xFF, 0xDB, 0x00, 0x43,
        0x00, 0x03, 0x02, 0x02, 0x02, 0x02, 0x02, 0x03, 0x02, 0x02, 0x02, 0x03,
        0x03, 0x03, 0x03, 0x04, 0x06, 0x04, 0x04, 0x04, 0x04, 0x04, 0x08, 0x06,
        0x06, 0x05, 0x06, 0x09, 0x08, 0x0A, 0x0A, 0x09, 0x08, 0x09, 0x09, 0x0A,
        0x0C, 0x0F, 0x0C, 0x0A, 0x0B, 0x0E, 0x0B, 0x09, 0x09, 0x0D, 0x11, 0x0D,
        0x0E, 0x0F, 0x10, 0x10, 0x11, 0x10, 0x0A, 0x0C, 0x12, 0x13, 0x12, 0x10,
        0x13, 0x0F, 0x10, 0x10, 0x10, 0xFF, 0xC9, 0x00, 0x0B, 0x08, 0x00, 0x01,
        0x00, 0x01, 0x01, 0x01, 0x11, 0x00, 0xFF, 0xCC, 0x00, 0x06, 0x00, 0x10,
        0x10, 0x05, 0xFF, 0xDA, 0x00, 0x08, 0x01, 0x01, 0x00, 0x00, 0x3F, 0x00,
        0xD2, 0xCF, 0x20, 0xFF, 0xD9,
    ]
)

CONTAINER_XML = b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container">
  <ocf:rootfiles>
    <ocf:rootfile full-path="Contents/content.hpf" media-type="application/hwpml-package+xml"/>
  </ocf:rootfiles>
</ocf:container>
'''

CONTENT_HPF = b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<opf:package xmlns:opf="http://www.idpf.org/2007/opf/" version="" unique-identifier="" id="">
  <opf:metadata>
    <opf:title>Synthetic Quotation Template</opf:title>
    <opf:language>ko</opf:language>
  </opf:metadata>
  <opf:manifest>
    <opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>
    <opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>
    <opf:item id="logo1" href="BinData/logo1.png" media-type="image/png" isEmbeded="1"/>
  </opf:manifest>
  <opf:spine>
    <opf:itemref idref="header" linear="yes"/>
    <opf:itemref idref="section0" linear="yes"/>
  </opf:spine>
</opf:package>
'''

HEADER_XML = b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" version="1.4" secCnt="1">
  <hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/>
</hh:head>
'''

VALID_SECTION0_XML = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"
        xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"
        xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core">
  <hp:p id="1" paraPrIDRef="0" styleIDRef="0">
    <hp:run charPrIDRef="0">
      <hp:ctrl>
        <hp:header id="h1" applyPageType="BOTH">
          <hp:subList>
            <hp:p id="10" paraPrIDRef="0">
              <hp:run charPrIDRef="2"><hp:t>문서번호: {{header_title}}</hp:t></hp:run>
              <hp:linesegarray><hp:lineseg textpos="0" vertpos="0" horzsize="40000"/></hp:linesegarray>
            </hp:p>
          </hp:subList>
        </hp:header>
      </hp:ctrl>
    </hp:run>
    <hp:run charPrIDRef="0">
      <hp:ctrl>
        <hp:footer id="f1" applyPageType="BOTH">
          <hp:subList>
            <hp:p id="11" paraPrIDRef="0">
              <hp:run charPrIDRef="2"><hp:t>하단안내: {{footer_note}}</hp:t></hp:run>
            </hp:p>
          </hp:subList>
        </hp:footer>
      </hp:ctrl>
    </hp:run>
    <hp:run charPrIDRef="1"><hp:t>견적서 제목: {{doc_title}}</hp:t></hp:run>
    <hp:linesegarray><hp:lineseg textpos="0" vertpos="0" horzsize="40000"/></hp:linesegarray>
  </hp:p>

  <!-- Split placeholder across 3 hp:run/hp:t nodes to test lossless charPrIDRef=7 preservation -->
  <hp:p id="2" paraPrIDRef="0" styleIDRef="0">
    <hp:run charPrIDRef="7"><hp:t>수신: {{co</hp:t></hp:run>
    <hp:run charPrIDRef="8"><hp:t>mpany_</hp:t></hp:run>
    <hp:run charPrIDRef="9"><hp:t>name}} 귀하</hp:t></hp:run>
    <hp:linesegarray><hp:lineseg textpos="0" vertpos="0" horzsize="40000"/></hp:linesegarray>
  </hp:p>

  <!-- Untouched paragraph whose linesegarray MUST remain intact -->
  <hp:p id="3" paraPrIDRef="0" styleIDRef="0">
    <hp:run charPrIDRef="0"><hp:t>고정 안내 문구입니다.</hp:t></hp:run>
    <hp:linesegarray><hp:lineseg textpos="0" vertpos="1000" horzsize="40000"/></hp:linesegarray>
  </hp:p>

  <!-- Embedded logo image reference -->
  <hp:p id="4" paraPrIDRef="0">
    <hp:run charPrIDRef="0">
      <hp:pic id="pic1">
        <hc:img binaryItemIDRef="logo1" bright="0" contrast="0"/>
      </hp:pic>
    </hp:run>
  </hp:p>

  <!-- Dynamic table with header row, {{#items}} template row, and merged total row -->
  <hp:p id="5" paraPrIDRef="0">
    <hp:run charPrIDRef="0">
      <hp:tbl id="tbl1" rowCnt="3" colCnt="3">
        <hp:tr>
          <hp:tc><hp:cellAddr colAddr="0" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="18000" height="3000"/><hp:subList><hp:p id="101"><hp:run charPrIDRef="3"><hp:t>품목명</hp:t></hp:run></hp:p></hp:subList></hp:tc>
          <hp:tc><hp:cellAddr colAddr="1" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="8000" height="3000"/><hp:subList><hp:p id="102"><hp:run charPrIDRef="3"><hp:t>수량</hp:t></hp:run></hp:p></hp:subList></hp:tc>
          <hp:tc><hp:cellAddr colAddr="2" rowAddr="0"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="14000" height="3000"/><hp:subList><hp:p id="103"><hp:run charPrIDRef="3"><hp:t>금액</hp:t></hp:run></hp:p></hp:subList></hp:tc>
        </hp:tr>
        <hp:tr>
          <hp:tc><hp:cellAddr colAddr="0" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="18000" height="3000"/><hp:subList><hp:p id="201"><hp:run charPrIDRef="4"><hp:t>{{#items}}{{item_name}}</hp:t></hp:run><hp:linesegarray><hp:lineseg textpos="0"/></hp:linesegarray></hp:p></hp:subList></hp:tc>
          <hp:tc><hp:cellAddr colAddr="1" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="8000" height="3000"/><hp:subList><hp:p id="202"><hp:run charPrIDRef="4"><hp:t>{{qty}}</hp:t></hp:run></hp:p></hp:subList></hp:tc>
          <hp:tc><hp:cellAddr colAddr="2" rowAddr="1"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="14000" height="3000"/><hp:subList><hp:p id="203"><hp:run charPrIDRef="4"><hp:t>{{price}}{{/items}}</hp:t></hp:run></hp:p></hp:subList></hp:tc>
        </hp:tr>
        <hp:tr>
          <hp:tc><hp:cellAddr colAddr="0" rowAddr="2"/><hp:cellSpan colSpan="2" rowSpan="1"/><hp:cellSz width="26000" height="3000"/><hp:subList><hp:p id="301"><hp:run charPrIDRef="5"><hp:t>합계</hp:t></hp:run></hp:p></hp:subList></hp:tc>
          <hp:tc><hp:cellAddr colAddr="2" rowAddr="2"/><hp:cellSpan colSpan="1" rowSpan="1"/><hp:cellSz width="14000" height="3000"/><hp:subList><hp:p id="302"><hp:run charPrIDRef="5"><hp:t>{{total_amount}}</hp:t></hp:run></hp:p></hp:subList></hp:tc>
        </hp:tr>
      </hp:tbl>
    </hp:run>
  </hp:p>
</hs:sec>
'''.encode("utf-8")


def build_valid_template(dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b"application/hwp+zip")
        zf.writestr("META-INF/container.xml", CONTAINER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/content.hpf", CONTENT_HPF, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/header.xml", HEADER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", VALID_SECTION0_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("BinData/logo1.png", TINY_PNG, compress_type=zipfile.ZIP_DEFLATED)
    return dest


def build_bad_mimetype_hwpx(dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as zf:
        # Wrong order (not first) AND compressed (ZIP_DEFLATED)
        zf.writestr("META-INF/container.xml", CONTAINER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("mimetype", b"application/hwp+zip", compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/content.hpf", CONTENT_HPF, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/header.xml", HEADER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", VALID_SECTION0_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("BinData/logo1.png", TINY_PNG, compress_type=zipfile.ZIP_DEFLATED)
    return dest


def build_bad_table_hwpx(dest: Path) -> Path:
    bad_sec = VALID_SECTION0_XML.replace(b'rowCnt="3"', b'rowCnt="9"').replace(
        b'rowAddr="2"', b'rowAddr="7"'
    )
    with zipfile.ZipFile(dest, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b"application/hwp+zip")
        zf.writestr("META-INF/container.xml", CONTAINER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/content.hpf", CONTENT_HPF, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/header.xml", HEADER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", bad_sec, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("BinData/logo1.png", TINY_PNG, compress_type=zipfile.ZIP_DEFLATED)
    return dest


def build_xxe_hwpx(dest: Path, *, utf16: bool = False) -> Path:
    xxe_str = (
        '<?xml version="1.0" encoding="UTF-16"?>' if utf16 else '<?xml version="1.0" encoding="UTF-8"?>'
    ) + '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"><p>&xxe;</p></hs:sec>'
    payload = xxe_str.encode("utf-16-le") if utf16 else xxe_str.encode("utf-8")
    with zipfile.ZipFile(dest, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b"application/hwp+zip")
        zf.writestr("META-INF/container.xml", CONTAINER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/content.hpf", CONTENT_HPF, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/header.xml", HEADER_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", payload, compress_type=zipfile.ZIP_DEFLATED)
    return dest


def build_zipbomb_hwpx(dest: Path) -> Path:
    # 2 MB of zero bytes compresses to ~2 KB (>500x compression ratio -> triggers ZIP_BOMB_RATIO)
    with zipfile.ZipFile(dest, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b"application/hwp+zip")
        zf.writestr("Contents/section0.xml", b"A" * (2 * 1024 * 1024), compress_type=zipfile.ZIP_DEFLATED)
    return dest


def build_duplicate_entry_hwpx(dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b"application/hwp+zip")
        zf.writestr("Contents/section0.xml", VALID_SECTION0_XML, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("Contents/section0.xml", VALID_SECTION0_XML, compress_type=zipfile.ZIP_DEFLATED)
    return dest
