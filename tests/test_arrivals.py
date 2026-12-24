from iett_tracker.arrivals import IettArrivalProvider


def test_arrival_parser_extracts_eta_and_time():
    html = '<div id="departure"><div class="line-item">Kartal (14:20) 7 dk</div></div>'
    result = IettArrivalProvider()._parse(html, "KM34")
    assert result["arrivals"][0].eta_minutes == 7
    assert result["arrivals"][0].departure_time == "14:20"


def test_arrival_is_kept_when_line_code_appears_in_the_time():
    html = """<div id="departure">
        <div class="line-item"><span>34</span><p>AVCILAR-ZİNCİRLİKUYU<small> MECİDİYEKÖY </small></p></div>
        <div class="line-item"><p>Kalktığı Durak <small>Varış Süresi</small></p></div>
        <div class="line-item"><p>AVCILAR <b>(13:34) 5 dk</b></p></div>
    </div>"""
    arrivals = IettArrivalProvider()._parse(html, "34")["arrivals"]
    assert [(a.origin, a.departure_time, a.eta_minutes) for a in arrivals] == [("AVCILAR", "13:34", 5)]
