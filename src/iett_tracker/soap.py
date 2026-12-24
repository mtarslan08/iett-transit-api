"""api.ibb.gov.tr üzerindeki İETT ASMX servislerine doğrudan SOAP çağrısı."""
import json
import xml.etree.ElementTree as ET

import httpx

# ET.ParseError bir ValueError değildir; İETT hata sayfası döndürdüğünde oluşur.
SOURCE_ERRORS = (httpx.HTTPError, ValueError, TypeError, AttributeError, ET.ParseError)


def call_soap(wsdl_url: str, method: str, content: str, timeout: float) -> list[dict]:
    """WSDL'lerdeki AuthHeader tanımı bozuk olduğu için ASMX metodunu doğrudan çağırır."""
    envelope = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" xmlns:ns1="http://tempuri.org/">'
        f"{content}</SOAP-ENV:Envelope>"
    )
    response = httpx.post(wsdl_url.split("?", 1)[0], content=envelope.encode(), headers={
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": f'"http://tempuri.org/{method}"',
    }, timeout=timeout)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    result = next((node.text for node in root.iter() if node.tag.endswith("Result") and node.text), None)
    if not result:
        raise ValueError(f"İETT {method} yanıtında sonuç bulunamadı")
    return json.loads(result)
