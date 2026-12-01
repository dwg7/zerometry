//! zm-mltbench: decode every tile of an MLT PMTiles archive and time it.
//!
//!   zm-mltbench ARCHIVE.pmtiles [PASSES]
//!
//! Prints one TSV line per tile on the first pass (z x y bytes layers
//! features vertices z_vertices decode_us) and a summary for all passes.
//! A minimal PMTiles v3 reader is built in (gzip or no internal compression).

use std::io::Read;
use std::time::Instant;

use mlt_core::{Decoder, Layer, Parser};

fn varint(b: &[u8], p: &mut usize) -> u64 {
    let (mut v, mut s) = (0u64, 0);
    loop {
        let c = b[*p];
        *p += 1;
        v |= u64::from(c & 0x7f) << s;
        if c & 0x80 == 0 {
            return v;
        }
        s += 7;
    }
}

fn u64le(b: &[u8], o: usize) -> u64 {
    u64::from_le_bytes(b[o..o + 8].try_into().unwrap())
}

fn inflate(data: &[u8], comp: u8) -> Vec<u8> {
    match comp {
        1 => data.to_vec(),
        2 => {
            let mut out = Vec::new();
            flate2::read::GzDecoder::new(data).read_to_end(&mut out).unwrap();
            out
        }
        c => panic!("unsupported internal compression {c}"),
    }
}

struct Entry {
    tile_id: u64,
    offset: u64,
    length: u64,
    run: u64,
}

fn directory(raw: &[u8]) -> Vec<Entry> {
    let mut p = 0;
    let n = varint(raw, &mut p) as usize;
    let mut e: Vec<Entry> = (0..n).map(|_| Entry { tile_id: 0, offset: 0, length: 0, run: 0 }).collect();
    let mut last = 0;
    for x in e.iter_mut() {
        last += varint(raw, &mut p);
        x.tile_id = last;
    }
    for x in e.iter_mut() {
        x.run = varint(raw, &mut p);
    }
    for x in e.iter_mut() {
        x.length = varint(raw, &mut p);
    }
    for i in 0..n {
        let v = varint(raw, &mut p);
        e[i].offset = if v == 0 && i > 0 { e[i - 1].offset + e[i - 1].length } else { v - 1 };
    }
    e
}

/// Hilbert tile id -> (z, x, y), as in the PMTiles v3 spec.
fn zxy(id: u64) -> (u8, u32, u32) {
    let mut acc = 0u64;
    for z in 0..32u8 {
        let n = 1u64 << (2 * z);
        if id < acc + n {
            let (mut x, mut y) = (0u64, 0u64);
            let mut t = id - acc;
            let mut s = 1u64;
            while s < (1u64 << z) {
                let rx = 1 & (t / 2);
                let ry = 1 & (t ^ rx);
                if ry == 0 {
                    if rx == 1 {
                        x = s - 1 - x;
                        y = s - 1 - y;
                    }
                    std::mem::swap(&mut x, &mut y);
                }
                x += s * rx;
                y += s * ry;
                t /= 4;
                s *= 2;
            }
            return (z, x as u32, y as u32);
        }
        acc += n;
    }
    unreachable!()
}

fn collect(buf: &[u8], comp: u8, dir_off: u64, dir_len: u64, leaf_off: u64, out: &mut Vec<Entry>) {
    let raw = inflate(&buf[dir_off as usize..(dir_off + dir_len) as usize], comp);
    for e in directory(&raw) {
        if e.run == 0 {
            collect(buf, comp, leaf_off + e.offset, e.length, leaf_off, out);
        } else {
            out.push(e);
        }
    }
}

fn peak_rss_kb() -> Option<u64> {
    let s = std::fs::read_to_string("/proc/self/status").ok()?;
    let l = s.lines().find(|l| l.starts_with("VmHWM:"))?;
    l.split_whitespace().nth(1)?.parse().ok()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let path = args.get(1).expect("usage: zm-mltbench ARCHIVE.pmtiles [PASSES]");
    let passes: usize = args.get(2).map_or(5, |s| s.parse().unwrap());
    let t_read = Instant::now();
    let buf = std::fs::read(path).unwrap();
    assert_eq!(&buf[0..7], b"PMTiles", "not a PMTiles archive");
    assert_eq!(buf[7], 3, "PMTiles version");
    let (comp, tcomp, ttype) = (buf[97], buf[98], buf[99]);
    let mut entries = Vec::new();
    collect(&buf, comp, u64le(&buf, 8), u64le(&buf, 16), u64le(&buf, 40), &mut entries);
    let data_off = u64le(&buf, 56);
    let read_ms = t_read.elapsed().as_secs_f64() * 1e3;
    eprintln!(
        "# {path}: {} bytes, {} tile entries, tile_type={ttype} tile_compression={tcomp}, read+dir {read_ms:.1} ms",
        buf.len(),
        entries.len()
    );
    assert_eq!(tcomp, 1, "this bench expects uncompressed tiles");

    let mut per_tile: Vec<f64> = Vec::new();
    let mut pass_ms: Vec<f64> = Vec::new();
    println!("z\tx\ty\tbytes\tlayers\tfeatures\tvertices\tz_vertices\tdecode_us");
    for pass in 0..passes {
        let t_pass = Instant::now();
        for e in &entries {
            let s = (data_off + e.offset) as usize;
            let tile = &buf[s..s + e.length as usize];
            let t0 = Instant::now();
            // A fresh Decoder per tile: its memory budget accumulates across calls.
            let mut dec = Decoder::default();
            let layers = Parser::default().parse_layers(tile).unwrap();
            let parsed = dec.decode_all(layers).unwrap();
            let us = t0.elapsed().as_secs_f64() * 1e6;
            if pass == 0 {
                let (mut feats, mut verts, mut zverts) = (0usize, 0usize, 0usize);
                for l in &parsed {
                    let l01 = match l {
                        Layer::Tag01(l) => l,
                        Layer::Tag02(l) => l.layer(),
                        _ => continue,
                    };
                    feats += l01.feature_count();
                    let g = l01.geometry_values();
                    let n = g.vertices().map_or(0, |v| v.len() / g.stride());
                    verts += n;
                    if g.stride() == 3 {
                        zverts += n;
                    }
                }
                let (z, x, y) = zxy(e.tile_id);
                println!("{z}\t{x}\t{y}\t{}\t{}\t{feats}\t{verts}\t{zverts}\t{us:.0}", e.length, parsed.len());
                per_tile.push(us);
            }
        }
        pass_ms.push(t_pass.elapsed().as_secs_f64() * 1e3);
    }
    per_tile.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let q = |f: f64| per_tile[((per_tile.len() - 1) as f64 * f).round() as usize];
    pass_ms.sort_by(|a, b| a.partial_cmp(b).unwrap());
    eprintln!(
        "# tiles {}  per-tile decode (pass 1) median {:.0} us, p95 {:.0} us, max {:.0} us",
        per_tile.len(),
        q(0.5),
        q(0.95),
        q(1.0)
    );
    eprintln!(
        "# all tiles per pass ({} passes): min {:.1} ms, median {:.1} ms, max {:.1} ms; peak RSS {:?} kB",
        passes,
        pass_ms[0],
        pass_ms[pass_ms.len() / 2],
        pass_ms[pass_ms.len() - 1],
        peak_rss_kb()
    );
}
