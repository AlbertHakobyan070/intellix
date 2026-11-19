//! The golden `contracts/golden/studio_engine_frames.v1.json` read natively (docs/contracts/M7.md section 30.5, S3; ADR-0017
//! Decision 4: one golden, three readers). tests/studio/engine_frames.mjs writes it with encode.js and the committed module;
//! here every frame hash must hold for the native build too, and E3 holds over its real records. The JSON reader below is
//! test-only and complete for what the golden holds (no crate: the crate has zero dependencies, dev-dependencies included).

use std::path::Path;

use studio_engine::engine::Engine;

#[derive(Debug, Clone, PartialEq)]
enum Json {
    Null,
    Bool(bool),
    Num(f64),
    Str(String),
    Arr(Vec<Json>),
    Obj(Vec<(String, Json)>),
}

impl Json {
    fn get(&self, key: &str) -> &Json {
        match self {
            Json::Obj(fields) => &fields.iter().find(|(k, _)| k == key).unwrap_or_else(|| panic!("no key {key}")).1,
            _ => panic!("not an object at {key}"),
        }
    }
    fn arr(&self) -> &[Json] {
        match self {
            Json::Arr(items) => items,
            _ => panic!("not an array"),
        }
    }
    fn num(&self) -> f64 {
        match self {
            Json::Num(n) => *n,
            _ => panic!("not a number"),
        }
    }
    fn int(&self) -> i32 {
        let n = self.num();
        assert!(n.fract() == 0.0 && n >= i32::MIN as f64 && n <= i32::MAX as f64, "{n} is not an i32");
        n as i32
    }
    fn str(&self) -> &str {
        match self {
            Json::Str(s) => s,
            _ => panic!("not a string"),
        }
    }
}

struct Reader<'a> {
    s: &'a [u8],
    i: usize,
}

impl Reader<'_> {
    fn ws(&mut self) {
        while self.i < self.s.len() && matches!(self.s[self.i], b' ' | b'\n' | b'\t' | b'\r') {
            self.i += 1;
        }
    }
    fn eat(&mut self, c: u8) {
        self.ws();
        assert_eq!(self.s.get(self.i), Some(&c), "expected {} at byte {}", c as char, self.i);
        self.i += 1;
    }
    fn value(&mut self) -> Json {
        self.ws();
        match self.s[self.i] {
            b'{' => {
                self.i += 1;
                let mut fields = Vec::new();
                self.ws();
                if self.s[self.i] == b'}' {
                    self.i += 1;
                    return Json::Obj(fields);
                }
                loop {
                    let Json::Str(key) = self.value() else { panic!("a key is a string") };
                    self.eat(b':');
                    fields.push((key, self.value()));
                    self.ws();
                    self.i += 1;
                    if self.s[self.i - 1] == b'}' {
                        return Json::Obj(fields);
                    }
                    assert_eq!(self.s[self.i - 1], b',');
                }
            }
            b'[' => {
                self.i += 1;
                let mut items = Vec::new();
                self.ws();
                if self.s[self.i] == b']' {
                    self.i += 1;
                    return Json::Arr(items);
                }
                loop {
                    items.push(self.value());
                    self.ws();
                    self.i += 1;
                    if self.s[self.i - 1] == b']' {
                        return Json::Arr(items);
                    }
                    assert_eq!(self.s[self.i - 1], b',');
                }
            }
            b'"' => {
                self.i += 1;
                let mut out = String::new();
                while self.s[self.i] != b'"' {
                    if self.s[self.i] == b'\\' {
                        self.i += 1;
                        match self.s[self.i] {
                            b'n' => out.push('\n'),
                            b't' => out.push('\t'),
                            b'u' => {
                                let hex = std::str::from_utf8(&self.s[self.i + 1..self.i + 5]).unwrap();
                                out.push(char::from_u32(u32::from_str_radix(hex, 16).unwrap()).unwrap_or('?'));
                                self.i += 4;
                            }
                            c => out.push(c as char),
                        }
                        self.i += 1;
                    } else {
                        let start = self.i;
                        while self.s[self.i] != b'"' && self.s[self.i] != b'\\' {
                            self.i += 1;
                        }
                        out.push_str(std::str::from_utf8(&self.s[start..self.i]).unwrap());
                    }
                }
                self.i += 1;
                Json::Str(out)
            }
            b't' => {
                self.i += 4;
                Json::Bool(true)
            }
            b'f' => {
                self.i += 5;
                Json::Bool(false)
            }
            b'n' => {
                self.i += 4;
                Json::Null
            }
            _ => {
                let start = self.i;
                while self.i < self.s.len() && matches!(self.s[self.i], b'-' | b'+' | b'.' | b'e' | b'E' | b'0'..=b'9') {
                    self.i += 1;
                }
                Json::Num(std::str::from_utf8(&self.s[start..self.i]).unwrap().parse().unwrap())
            }
        }
    }
}

fn parse(text: &str) -> Json {
    let mut reader = Reader { s: text.as_bytes(), i: 0 };
    let value = reader.value();
    reader.ws();
    assert_eq!(reader.i, text.len(), "trailing bytes");
    value
}

fn golden() -> Json {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("../contracts/golden/studio_engine_frames.v1.json");
    let text = std::fs::read_to_string(&path).expect("the golden exists: node tests/studio/engine_frames.mjs <root> --bless");
    parse(&text)
}

fn fnv1a64(out: &[f32]) -> String {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for x in out {
        for b in x.to_le_bytes() {
            h ^= b as u64;
            h = h.wrapping_mul(0x0000_0100_0000_01b3);
        }
    }
    format!("{h:016x}")
}

fn records(batch: &Json) -> Vec<[i32; 8]> {
    batch.get("records").arr().iter().map(|r| {
        let v: Vec<i32> = r.arr().iter().map(Json::int).collect();
        v.try_into().expect("a record is 8 integers")
    }).collect()
}

fn settle(e: &mut Engine, case: &Json) {
    let view: Vec<i32> = case.get("view").arr().iter().map(Json::int).collect();
    let stop: Vec<i32> = case.get("stop").arr().iter().map(Json::int).collect();
    let motion: Vec<i32> = case.get("motion").arr().iter().map(Json::int).collect();
    e.view(view[0] as u32, view[1] as u32, view[2] as u32, view[3] as u32);
    e.stop(stop[0] as u32, stop[1] as u32);
    e.orbit(case.get("orbit").int());
    e.motion(motion[0] as u32, motion[1] as u32);
}

#[test]
fn the_json_reader_reads_what_the_golden_holds() {
    let v = parse(r#"{"a": [1, -2.5e1, "x\"y", true, false, null, {}], "b": []}"#);
    assert_eq!(v.get("a").arr()[1], Json::Num(-25.0));
    assert_eq!(v.get("a").arr()[2], Json::Str("x\"y".into()));
    assert_eq!(v.get("b").arr().len(), 0);
}

#[test]
fn every_golden_frame_hash_holds_natively() {
    let g = golden();
    assert_eq!(g.get("abi").int(), studio_engine::abi::ABI_VERSION as i32);
    let cases = g.get("cases").arr();
    let mut frames = 0;
    for scenario in g.get("scenarios").arr() {
        let name = scenario.get("name").str();
        let mut e = Engine::boxed();
        for (k, batch) in scenario.get("batches").arr().iter().enumerate() {
            assert_eq!(e.ingest_records(&records(batch)), 0, "{name} batch {k}");
            for frame in batch.get("frames").arr() {
                let case = &cases[frame.get("case").int() as usize];
                settle(&mut e, case);
                e.step(frame.get("t_ms").num());
                assert_eq!(fnv1a64(e.out()), frame.get("fnv1a64").str(), "{name} batch {k} case {}", frame.get("case").int());
                frames += 1;
            }
        }
    }
    assert!(frames > 0);
}

#[test]
fn e3_over_the_golden_records_a_replay_equals_the_live_fold() {
    let g = golden();
    let case = &g.get("cases").arr()[0];
    for scenario in g.get("scenarios").arr() {
        let batches = scenario.get("batches").arr();
        let mut live = Engine::boxed();
        let mut all = Vec::new();
        let mut last = 0.0f64;
        for batch in batches {
            let recs = records(batch);
            assert_eq!(live.ingest_records(&recs), 0);
            for frame in batch.get("frames").arr() {
                last = last.max(frame.get("t_ms").num());
                live.step(frame.get("t_ms").num());
            }
            all.extend(recs);
        }
        let mut replay = Engine::boxed();
        assert_eq!(replay.ingest_records(&all), 0);
        settle(&mut live, case);
        settle(&mut replay, case);
        live.step(last + 2000.0);
        replay.step(last + 2000.0);
        assert_eq!(fnv1a64(live.out()), fnv1a64(replay.out()), "{}", scenario.get("name").str());
    }
}
