//! Experimental all-loaded sparse world. Every redstone operation is performed
//! by the pinned MCHPRS engine; this layer only stores/imports actual blocks.
use mchprs_blocks::block_entities::BlockEntity;
use mchprs_blocks::blocks::Block;
use mchprs_blocks::{BlockFace, BlockPos};
use mchprs_world::storage::{Chunk, ChunkSection};
use mchprs_world::{TickEntry, TickPriority, World};
use serde::Deserialize;
use std::collections::{HashMap, HashSet};
use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, BufWriter, Read, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::time::Instant;

const SECTIONS: usize = 24;
const Y_OFFSET: i32 = 64;
// Determine registry identity from actual linked native states, never a marker
// feature. Prepared builds bind that identity to the audited source patch.
const TERRAIN_PATCH_SHA256: &str = "8ebd0e097d07e93a6b2b158e08ad19c2660b0b7e2521c6b6d34a4583a10bfbdc";
const CASED_PATCH_SHA256: &str = "a02e52d085ea8515e513097a3b81260be96d1aa792a4866213270c4229a7fa5f";
fn linked_registry_description() -> &'static str {
    let names=["minecraft:bedrock","minecraft:dirt","minecraft:grass_block"];
    let implemented:Vec<_>=names.iter().map(|name|Block::from_name(name)).collect();
    if implemented.iter().all(Option::is_none) {
        assert!(option_env!("SHAMA_TERRAIN_PATCH_SHA256").is_none(),"unmodified registry cannot claim a terrain patch");
        "unmodified pinned registry"
    } else {
        assert!(implemented.iter().all(Option::is_some),"partial native terrain registry");
        for (block,id) in implemented.iter().zip([79,10,9]) {
            let block=block.unwrap();
            assert_eq!(block.get_id(),id,"native terrain registry identity changed");
            assert_eq!(Block::from_id(id),block);
            assert!(block.is_solid() && block.is_cube());
        }
        if let Some(glass) = Block::from_name("minecraft:tinted_glass") {
            assert_eq!(option_env!("SHAMA_TERRAIN_PATCH_SHA256"),Some(CASED_PATCH_SHA256));
            assert_eq!(glass.get_id(),22317);
            assert_eq!(Block::from_id(22317),glass);
            assert_eq!(glass.get_name(),"minecraft:tinted_glass");
            assert!(glass.is_glass() && glass.is_cube() && !glass.is_solid());
            return "pinned registry plus native terrain and tinted glass";
        }
        assert_eq!(option_env!("SHAMA_TERRAIN_PATCH_SHA256"),Some(TERRAIN_PATCH_SHA256),"native terrain registry requires its audited source digest");
        "pinned registry plus explicit native bedrock/dirt/grass states"
    }
}

mod snapshot;
mod lazy_storage;
use lazy_storage::{StoredChunk, StoredSection};
mod pending;
use pending::PendingTicks;
#[cfg(feature = "owned_compiler")]
use mchprs_redpiler::{Compiler, CompilerOptions, SparseCompileDomain, SparseCompilerWorld, SparseSection};

struct HashedReader {
    source: File,
    hash_input: ChildStdin,
}

impl Read for HashedReader {
    fn read(&mut self, bytes: &mut [u8]) -> std::io::Result<usize> {
        let count = self.source.read(bytes)?;
        self.hash_input.write_all(&bytes[..count])?;
        Ok(count)
    }
}

fn hashing_reader(path: &str) -> (BufReader<HashedReader>, Child) {
    let source = File::open(path).expect("input file");
    // Hash the exact bytes consumed by the parser, using bounded pipes rather
    // than rereading a possibly replaced file or retaining a second JSON copy.
    let mut hasher = Command::new("sha256sum")
        .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()
        .expect("sha256sum is required to bind runtime evidence to imported bytes");
    let hash_input = hasher.stdin.take().expect("hash input pipe");
    (BufReader::new(HashedReader { source, hash_input }), hasher)
}

fn finish_hash(hasher: Child) -> String {
    let result = hasher.wait_with_output().expect("stream hash process");
    assert!(result.status.success(), "stream hashing failed");
    let output = String::from_utf8(result.stdout).expect("stream hash UTF-8");
    let digest = output.split_whitespace().next().expect("missing stream hash");
    assert!(digest.len() == 64 && digest.bytes().all(|byte| byte.is_ascii_hexdigit()), "invalid stream hash");
    digest.to_string()
}

const TRACE_SCHEMA: &str = "shama-mchprs-trace-jsonl-v1";

fn trace_source_sha256() -> String {
    // Bind the actual compile-time local harness, including its locked manifest.
    // Filename + NUL + little-endian u64 byte length + bytes, in this order.
    let sources = [
        ("Cargo.toml", include_bytes!("../Cargo.toml").as_slice()),
        ("Cargo.lock", include_bytes!("../Cargo.lock").as_slice()),
        ("src/lazy_storage.rs", include_bytes!("lazy_storage.rs").as_slice()),
        ("src/main.rs", include_bytes!("main.rs").as_slice()),
        ("src/pending.rs", include_bytes!("pending.rs").as_slice()),
        ("src/snapshot.rs", include_bytes!("snapshot.rs").as_slice()),
    ];
    let mut hasher=Command::new("sha256sum").stdin(Stdio::piped()).stdout(Stdio::piped())
        .spawn().expect("trace source hash process");
    {
        let input=hasher.stdin.as_mut().unwrap();
        for (name,bytes) in sources {
            input.write_all(name.as_bytes()).unwrap();input.write_all(&[0]).unwrap();
            input.write_all(&(bytes.len() as u64).to_le_bytes()).unwrap();input.write_all(bytes).unwrap();
        }
    }
    drop(hasher.stdin.take());
    finish_hash(hasher)
}

struct RunOptions {
    maximum_chunks: usize,
    snapshot_path: Option<String>,
    trace_path: Option<String>,
}

fn parse_run_options(args:&[String]) -> RunOptions {
    assert!(args.len()>=3,"usage: sparse-runner WORLD.jsonl SCENARIO.json [MAX_CHUNKS] [--snapshot OUTPUT.jsonl] [--trace-jsonl TRACE.jsonl]");
    let mut index=3;
    let maximum_chunks=if args.get(index).is_some_and(|value|!value.starts_with("--")) {
        index+=1;args[index-1].parse().expect("MAX_CHUNKS")
    } else {100_000};
    let (mut snapshot_path,mut trace_path)=(None,None);
    while index<args.len() {
        let value=args.get(index+1).expect("missing sparse runner option path").clone();
        match args[index].as_str() {
            "--snapshot"=>{assert!(snapshot_path.is_none(),"duplicate snapshot output");snapshot_path=Some(value);},
            "--trace-jsonl"=>{assert!(trace_path.is_none(),"duplicate trace output");trace_path=Some(value);},
            _=>panic!("invalid sparse runner arguments"),
        }
        index+=2;
    }
    RunOptions {maximum_chunks,snapshot_path,trace_path}
}

struct TraceWriter {
    path: String,
    output: BufWriter<File>,
    hash_input: Option<BufWriter<ChildStdin>>,
    hasher: Option<Child>,
    bytes: u64,
    samples: u64,
    expected_samples: u64,
    initial_ticks: u64,
    contacts: usize,
    bits: Vec<u8>,
    header: serde_json::Value,
}

impl Write for TraceWriter {
    fn write(&mut self,bytes:&[u8])->std::io::Result<usize> {
        self.output.write_all(bytes)?;
        self.hash_input.as_mut().expect("trace hash input closed").write_all(bytes)?;
        self.bytes=self.bytes.checked_add(bytes.len() as u64).expect("trace byte count overflow");
        Ok(bytes.len())
    }
    fn flush(&mut self)->std::io::Result<()> {
        self.output.flush()?;
        if let Some(input)=self.hash_input.as_mut() {input.flush()?;}
        Ok(())
    }
}

impl TraceWriter {
    fn new(path:&str,header:serde_json::Value)->Self {
        assert_eq!(header["kind"],"header");assert_eq!(header["schema"],TRACE_SCHEMA);
        let contacts=header["contacts"].as_array().expect("trace contact inventory").len();
        let expected_samples=header["sample_count"].as_u64().expect("trace sample count");
        let initial_ticks=header["initial_ticks"].as_u64().expect("initial trace ticks");
        assert!(contacts>0 && expected_samples>0,"trace requires every selected contact and observed tick");
        initial_ticks.checked_add(expected_samples).expect("trace total tick overflow");
        expected_samples.checked_mul(contacts as u64).expect("trace observation count overflow");
        let output=OpenOptions::new().create_new(true).write(true).open(path)
            .expect("exclusive trace output; existing files are never overwritten");
        let mut hasher=Command::new("sha256sum").stdin(Stdio::piped()).stdout(Stdio::piped())
            .spawn().expect("trace hash process");
        let hash_input=BufWriter::new(hasher.stdin.take().unwrap());
        let mut result=Self {path:path.to_string(),output:BufWriter::new(output),hash_input:Some(hash_input),
            hasher:Some(hasher),bytes:0,samples:0,expected_samples,initial_ticks,contacts,
            bits:vec![0;contacts.div_ceil(8)],header};
        result.record(&result.header.clone());
        result
    }
    fn record(&mut self,value:&serde_json::Value) {
        serde_json::to_writer(&mut *self,value).expect("trace JSON record write");
        self.write_all(b"\n").expect("trace newline write");
        // Keep every completed record available after an assertion/panic. There
        // is no replacement/cleanup path that could erase an incomplete trace.
        self.flush().expect("trace record flush");
    }
    fn sample(&mut self,tick:usize,values:impl IntoIterator<Item=bool>) {
        assert!(self.samples<self.expected_samples,"extra trace sample");
        assert_eq!(tick as u64,self.initial_ticks+self.samples+1,"missing/reordered actual trace tick");
        self.bits.fill(0);
        let mut count=0;
        for (index,value) in values.into_iter().enumerate() {
            assert!(index<self.contacts,"extra trace contact");
            if value {self.bits[index/8]|=1<<(index%8);}
            count+=1;
        }
        assert_eq!(count,self.contacts,"missing trace contact");
        const HEX:&[u8;16]=b"0123456789abcdef";
        let mut packed=String::with_capacity(self.bits.len()*2);
        for byte in &self.bits {packed.push(HEX[(byte>>4) as usize] as char);packed.push(HEX[(byte&15) as usize] as char);}
        self.record(&serde_json::json!({"kind":"sample","sequence":self.samples,"tick":tick,"bits":packed}));
        self.samples+=1;
    }
    fn finish(mut self,mut footer:serde_json::Value)->serde_json::Value {
        assert_eq!(self.samples,self.expected_samples,"incomplete actual trace");
        assert_eq!(footer["backend"],self.header["backend"],"trace backend changed");
        footer["kind"]=serde_json::json!("complete");
        footer["samples"]=serde_json::json!(self.samples);
        footer["contacts"]=serde_json::json!(self.contacts);
        footer["observations"]=serde_json::json!(self.samples*self.contacts as u64);
        footer["ticks"]=serde_json::json!(self.initial_ticks+self.samples);
        self.record(&footer);
        self.output.get_ref().sync_all().expect("trace file fsync");
        assert_eq!(self.output.get_ref().metadata().unwrap().len(),self.bytes,"trace output byte count changed");
        drop(self.hash_input.take());
        let digest=finish_hash(self.hasher.take().unwrap());
        serde_json::json!({"path":self.path,"schema":TRACE_SCHEMA,"sha256":digest,"bytes":self.bytes,
            "header":self.header,"samples":self.samples,"contacts":self.contacts,
            "observations":self.samples*self.contacts as u64})
    }
}

impl Drop for TraceWriter {
    fn drop(&mut self) {
        let _=self.flush();
        drop(self.hash_input.take());
        if let Some(mut hasher)=self.hasher.take() {let _=hasher.wait();}
    }
}

#[derive(Deserialize)]
struct State {
    name: String,
    #[serde(default)]
    properties: HashMap<String, String>,
}

impl State {
    fn block(&self) -> Block {
        let mut block = Block::from_name(&self.name)
            .unwrap_or_else(|| panic!("MCHPRS does not implement {}", self.name));
        block.set_properties(self.properties.iter().map(|(k,v)| (k.as_str(),v.as_str())).collect());
        let actual:HashMap<String,String>=block.properties().into_iter().map(|(k,v)|(k.to_string(),v)).collect();
        assert_eq!(actual,self.properties,"engine state would lose/change native properties for {}",self.name);
        assert_eq!(block.get_name(),self.name,"engine state would change native block identity");
        assert_eq!(Block::from_id(block.get_id()),block,"native state ID does not round-trip");
        block
    }
}

#[derive(Deserialize)]
#[serde(tag="kind")]
enum Record {
    #[serde(rename="header")]
    Header { schema: String, surface_y: Option<i32>, source: serde_json::Value },
    #[serde(rename="section")]
    Section { chunk: [i32;2], y: i32, bits: u8, palette: Vec<State>, data: Vec<u64>, nonair: u32 },
    #[serde(rename="uniform_section")]
    UniformSection { chunk: [i32;2], y: i32, state: State, nonair: u32 },
    #[serde(rename="comparator")]
    Comparator { pos: [i32;3], output_strength: u8 },
    #[serde(rename="complete")]
    Complete { chunks: usize, sections: usize, nonair: u64, comparators: usize },
}

fn native_section(bits:u8,palette:Vec<State>,data:Vec<u64>,nonair:u32)->StoredSection {
    assert!((4..=12).contains(&bits));
    assert!(!palette.is_empty() && palette.len()<=4096,"invalid native palette length");
    let expected_bits=4u8.max((usize::BITS-(palette.len()-1).leading_zeros()) as u8);
    assert_eq!(bits,expected_bits,"native palette bit width does not match its length");
    let ids:Vec<u32>=palette.iter().map(|s|s.block().get_id()).collect();
    assert!(ids.iter().all(|id|*id<32768),"state outside pinned engine ID range");
    assert_eq!(ids.iter().copied().collect::<HashSet<_>>().len(),ids.len(),"duplicate native palette state");
    let per_long=64/bits as usize;
    assert_eq!(data.len(),4096usize.div_ceil(per_long));
    let mask=(1u64<<bits)-1;
    let mut actual=0;
    let mut direct=if bits>=9 {vec![0u64;1024]} else {Vec::new()};
    for index in 0..4096 {
        let palette_id=((data[index/per_long]>>((index%per_long)*bits as usize))&mask) as usize;
        let id=*ids.get(palette_id).expect("native palette index out of range");
        actual+=u32::from(id!=0);
        if bits>=9 {direct[index/4]|=(id as u64)<<((index%4)*15);}
    }
    assert_eq!(actual,nonair,"native non-air count mismatch");
    // Native Anvil still uses a local palette above 8 bits. Pinned MCHPRS
    // interprets 9+ bits as direct IDs, so repack without changing any state.
    StoredSection::native(if bits>=9 {ChunkSection::from_raw(direct,15,Vec::new(),actual)}
    else {ChunkSection::from_raw(data,bits,ids,actual)})
}

fn uniform_native_section(state:State,nonair:u32)->StoredSection {
    let id=state.block().get_id();
    assert!(id<32768,"state outside pinned engine ID range");
    assert_eq!(nonair,if id==0 {0} else {4096},"uniform section non-air count mismatch");
    StoredSection::uniform(id)
}

fn register_section(chunk:[i32;2],y:i32,seen:&mut HashSet<(i32,i32,i32)>) {
    assert!((-4..20).contains(&y),"native section outside Java height");
    assert!(chunk.iter().all(|value| (i64::from(*value)*16>=-29_999_984) && (i64::from(*value)*16+15<=29_999_983)),
            "native chunk outside safe Java world border");
    assert!(seen.insert((chunk[0],y,chunk[1])),"duplicate native section");
}

struct SparseWorld {
    chunks: HashMap<(i32,i32),StoredChunk>,
    background: StoredChunk,
    pending: PendingTicks,
    maximum_chunks: usize,
    scheduled_total: u64,
    pending_peak: usize,
}

impl SparseWorld {
    fn new(surface_y: Option<i32>, maximum_chunks: usize) -> Self {
        let mut background = StoredChunk::empty(0,0,SECTIONS);
        if let Some(surface) = surface_y {
            assert!((-63..=319).contains(&surface));
            let required=|name:&str| Block::from_name(name)
                .unwrap_or_else(||panic!("MCHPRS registry does not implement native terrain {name}; refusing to omit or replace it")).get_id();
            let bedrock = required("minecraft:bedrock");
            let dirt = required("minecraft:dirt");
            let grass = required("minecraft:grass_block");
            for sy in 0..=((surface+Y_OFFSET)/16) as usize {
                let mut data=vec![0u64;256];
                let mut nonair=0;
                for index in 0..4096 {
                    let y=(sy*16+(index>>8)) as i32-Y_OFFSET;
                    let state=if y == -64 {1} else if y < surface {2} else if y == surface {3} else {0};
                    data[index/16] |= state << ((index%16)*4);
                    nonair += u32::from(state!=0);
                }
                background.replace_section(sy, StoredSection::native(ChunkSection::from_raw(data,4,vec![0,bedrock,dirt,grass],nonair)));
            }
        }
        Self {chunks:HashMap::new(),background,pending:PendingTicks::default(),maximum_chunks,
              scheduled_total:0,pending_peak:0}
    }

    fn ensure_chunk(&mut self, x:i32,z:i32) -> &mut StoredChunk {
        if !self.chunks.contains_key(&(x,z)) {
            assert!(self.chunks.len()<self.maximum_chunks,"explicit loaded-chunk memory limit reached; import is incomplete");
            let chunk=self.background.clone_at(x,z);
            self.chunks.insert((x,z),chunk);
        }
        self.chunks.get_mut(&(x,z)).unwrap()
    }

    fn tick(&mut self) {
        // Exact stable-priority ordering used by pinned PlotWorld/TestWorld.
        self.pending.begin_tick();
        while let Some(entry)=self.pending.pop_ready() {
            mchprs_redstone::tick(self.get_block(entry.pos),self,entry.pos);
        }
    }
}

impl World for SparseWorld {
    fn get_block_raw(&self,pos:BlockPos)->u32 {
        if !(0..384).contains(&pos.y) {return 0;}
        self.chunks.get(&(pos.x.div_euclid(16),pos.z.div_euclid(16)))
            .unwrap_or(&self.background).get_block((pos.x&15) as u32,pos.y as u32,(pos.z&15) as u32)
    }
    fn set_block_raw(&mut self,pos:BlockPos,block:u32)->bool {
        if !(0..384).contains(&pos.y) {return false;}
        if self.get_block_raw(pos)==block {return false;}
        self.ensure_chunk(pos.x.div_euclid(16),pos.z.div_euclid(16))
            .set_block((pos.x&15) as u32,pos.y as u32,(pos.z&15) as u32,block)
    }
    fn delete_block_entity(&mut self,pos:BlockPos) {
        if let Some(chunk)=self.chunks.get_mut(&(pos.x.div_euclid(16),pos.z.div_euclid(16))) {
            chunk.delete_block_entity(BlockPos::new(pos.x&15,pos.y,pos.z&15));
        }
    }
    fn get_block_entity(&self,pos:BlockPos)->Option<&BlockEntity> {
        self.chunks.get(&(pos.x.div_euclid(16),pos.z.div_euclid(16)))?
            .get_block_entity(BlockPos::new(pos.x&15,pos.y,pos.z&15))
    }
    fn set_block_entity(&mut self,pos:BlockPos,entity:BlockEntity) {
        self.ensure_chunk(pos.x.div_euclid(16),pos.z.div_euclid(16))
            .set_block_entity(BlockPos::new(pos.x&15,pos.y,pos.z&15),entity);
    }
    fn get_chunk(&self,x:i32,z:i32)->Option<&Chunk> {Some(self.chunks.get(&(x,z)).unwrap_or(&self.background).native())}
    fn get_chunk_mut(&mut self,x:i32,z:i32)->Option<&mut Chunk> {Some(self.ensure_chunk(x,z).native_mut())}
    fn schedule_tick(&mut self,pos:BlockPos,delay:u32,priority:TickPriority) {
        self.pending.push(TickEntry{pos,ticks_left:delay,tick_priority:priority});
        self.scheduled_total+=1;
        self.pending_peak=self.pending_peak.max(self.pending.len());
    }
    fn pending_tick_at(&mut self,pos:BlockPos)->bool {self.pending.contains(pos)}
}

#[derive(Deserialize)]
struct Step {
    #[serde(default)] drive:HashMap<String,bool>,
    #[serde(default)] use_blocks:Vec<[i32;3]>,
    ticks:usize,
    #[serde(default)] expect:HashMap<String,bool>,
    #[serde(default)] continuous:bool,
}

#[derive(Deserialize)]
struct Scenario {
    #[serde(default)] backend: Backend,
    #[serde(default)] inputs:HashMap<String,[i32;3]>,
    outputs:HashMap<String,[i32;3]>,
    initial_ticks:usize,
    #[serde(default)] capture_trace:bool,
    #[serde(default,deserialize_with="deserialize_trace_outputs")] trace_outputs:Option<Vec<String>>,
    steps:Vec<Step>,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, serde::Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Backend { #[default] Interpreted, Compiled }

#[cfg(feature = "owned_compiler")]
impl SparseCompilerWorld for SparseWorld {
    fn complete_compile_domain(&self) -> SparseCompileDomain {
        assert!(!self.chunks.is_empty(), "sparse compile requires an imported world");
        assert_eq!(self.background.section_count(), SECTIONS);
        assert_eq!(self.background.entity_count(), 0, "background has uncompiled entities");
        // Check actual authoritative background, including materialized changes.
        // It stays present in World for all support, neighbor and power queries.
        for sy in 0..SECTIONS {
            let section = self.background.section(sy);
            if section.block_count() == 0 { continue; }
            for index in 0..4096 {
                let block = Block::from_id(section.get_block(index & 15, index >> 8, (index >> 4) & 15));
                assert!(matches!(block.get_name(), "minecraft:air" | "minecraft:bedrock" |
                    "minecraft:dirt" | "minecraft:grass_block"),
                    "sparse background contains an uncompiled non-terrain block");
            }
        }
        let mut coordinates: Vec<_> = self.chunks.keys().copied().collect();
        coordinates.sort_unstable();
        let mut sections = Vec::new();
        for &(x, z) in &coordinates {
            let chunk = &self.chunks[&(x,z)];
            assert_eq!((chunk.x, chunk.z), (x,z), "stored chunk identity mismatch");
            assert_eq!(chunk.section_count(), SECTIONS, "incomplete native height inventory");
            for sy in 0..SECTIONS {
                if chunk.section(sy).block_count() != 0 {
                    sections.push(SparseSection { chunk_x:x, section_y:sy as i32, chunk_z:z });
                }
            }
        }
        let min_x = coordinates.iter().map(|p|p.0).min().unwrap().checked_mul(16).unwrap();
        let min_z = coordinates.iter().map(|p|p.1).min().unwrap().checked_mul(16).unwrap();
        let max_x = coordinates.iter().map(|p|p.0).max().unwrap().checked_mul(16).unwrap().checked_add(15).unwrap();
        let max_z = coordinates.iter().map(|p|p.1).max().unwrap().checked_mul(16).unwrap().checked_add(15).unwrap();
        SparseCompileDomain { bounds:(BlockPos::new(min_x,0,min_z),BlockPos::new(max_x,383,max_z)), sections }
    }
}

enum Runtime {
    Interpreted,
    #[cfg(feature = "owned_compiler")]
    Compiled {
        compiler: Box<Compiler>, bounds:(BlockPos,BlockPos), dirty:bool, finalized:bool,
        initial_scheduled:u64, compile_seconds:f64, publication_seconds:f64,
        domain_chunks:usize, domain_nonempty_sections:usize,
    },
}

impl Runtime {
    fn new(world:&mut SparseWorld, backend:Backend) -> Self {
        match backend {
            Backend::Interpreted => Self::Interpreted,
            Backend::Compiled => {
                #[cfg(feature = "owned_compiler")]
                {
                    let patch=option_env!("SHAMA_COMPILER_PATCH_SHA256").expect("owned compiler patch provenance is required");
                    assert!(patch.len()==64 && patch.bytes().all(|b|b.is_ascii_hexdigit()),"invalid owned compiler patch provenance");
                    let started=Instant::now();
                    let domain=world.complete_compile_domain();
                    let bounds=domain.bounds;
                    let domain_chunks=world.chunks.len();
                    let domain_nonempty_sections=domain.sections.len();
                    let initial_scheduled=world.scheduled_total;
                    let pending=std::mem::take(&mut world.pending).into_entries();
                    let expected_pending=pending.len();
                    let mut compiler=Box::<Compiler>::default();
                    compiler.compile_sparse(world,CompilerOptions::default(),pending,Default::default());
                    assert!(compiler.is_active(), "native sparse Direct compilation did not complete");
                    assert_eq!(compiler.pending_tick_count(),expected_pending,"initial callback transfer changed count");
                    compiler.flush(world);
                    Self::Compiled {compiler,bounds,dirty:false,finalized:false,initial_scheduled,
                        compile_seconds:started.elapsed().as_secs_f64(),publication_seconds:0.0,
                        domain_chunks,domain_nonempty_sections}
                }
                #[cfg(not(feature = "owned_compiler"))]
                panic!("compiled backend requires a prepared owned engine (--features owned_compiler)")
            }
        }
    }
    fn tick(&mut self,world:&mut SparseWorld) {
        match self {
            Self::Interpreted => world.tick(),
            #[cfg(feature = "owned_compiler")]
            Self::Compiled{compiler,dirty,finalized,..} => {
                assert!(!*finalized,"compiled runtime was finalized");
                assert!(world.pending.is_empty(),"interpreted queue acquired compiled work");
                compiler.tick(); compiler.flush(world); *dirty=true;
                assert!(world.pending.is_empty(),"interpreted queue acquired compiled work");
            }
        }
    }
    fn use_block(&mut self,world:&mut SparseWorld,p:BlockPos) {
        match self {
            Self::Interpreted => assert!(mchprs_redstone::on_use(world.get_block(p),world,p),
                "saved actuator did not accept use_blocks action"),
            #[cfg(feature = "owned_compiler")]
            Self::Compiled{compiler,dirty,finalized,..} => {
                assert!(!*finalized,"compiled runtime was finalized");
                assert!(world.pending.is_empty(),"interpreted queue acquired compiled work");
                assert!(matches!(world.get_block(p),Block::Lever{..}|Block::StoneButton{..}),
                    "compiled use_blocks requires a lever or stone button: {p:?}");
                compiler.on_use_block(p); compiler.flush(world); *dirty=true;
                assert!(world.pending.is_empty(),"interpreted queue acquired compiled work");
            }
        }
    }
    fn publish_observations(&mut self,_world:&mut SparseWorld,_needs_entities:bool) {
        #[cfg(feature = "owned_compiler")]
        if let Self::Compiled{compiler,bounds,dirty,finalized,publication_seconds,..}=self {
            assert!(!*finalized,"compiled runtime was finalized");
            if !*dirty || !_needs_entities { return; }
            let started=Instant::now();
            let world=_world;
            assert!(world.pending.is_empty(),"interpreted queue acquired compiled work");
            let count=compiler.pending_tick_count();
            compiler.reset(world,*bounds);
            assert_eq!(world.pending.len(),count,"native publication changed pending callback count");
            let pending=std::mem::take(&mut world.pending).into_entries();
            assert_eq!(world.complete_compile_domain().bounds,*bounds,"compiled topology/domain changed");
            compiler.compile_sparse(world,CompilerOptions::default(),pending,Default::default());
            assert!(compiler.is_active(),"native sparse Direct recompilation failed");
            assert_eq!(compiler.pending_tick_count(),count,"publication lost/duplicated pending callbacks");
            compiler.flush(world); *dirty=false;
            assert!(world.pending.is_empty(),"publication left two callback owners");
            *publication_seconds+=started.elapsed().as_secs_f64();
        }
    }
    fn pending_count(&self,world:&SparseWorld)->usize {
        match self {
            Self::Interpreted=>world.pending.len(),
            #[cfg(feature = "owned_compiler")]
            Self::Compiled{compiler,finalized,..}=>{
                assert!(world.pending.is_empty(),"interpreted queue acquired compiled work");
                if *finalized { 0 } else { compiler.pending_tick_count() }
            }
        }
    }
    fn has_pending_ticks(&mut self,world:&SparseWorld)->bool {
        #[cfg(feature = "owned_compiler")]
        if let Self::Compiled{compiler,finalized,..}=self {
            assert!(world.pending.is_empty(),"interpreted queue acquired compiled work");
            if !*finalized {
                assert_eq!(compiler.has_pending_ticks(),compiler.pending_tick_count()!=0);
                return compiler.has_pending_ticks();
            }
        }
        self.pending_count(world)!=0
    }
    fn prepare_snapshot(&mut self,world:&mut SparseWorld) {
        assert!(!self.has_pending_ticks(world),"snapshot requires zero pending scheduled ticks in the active backend");
        #[cfg(feature = "owned_compiler")]
        if let Self::Compiled{compiler,bounds,dirty,finalized,publication_seconds,..}=self {
            assert!(!*finalized,"snapshot preparation already finalized the compiler");
            let started=Instant::now();
            // Publish every actual comparator strength, even with wire-only probes.
            compiler.reset(world,*bounds);
            assert!(world.pending.is_empty(),"snapshot publication exported active callbacks");
            *dirty=false; *finalized=true;
            *publication_seconds+=started.elapsed().as_secs_f64();
        }
    }
    fn scheduled_total(&self,world:&SparseWorld)->u64 {
        match self {
            Self::Interpreted=>world.scheduled_total,
            #[cfg(feature = "owned_compiler")]
            Self::Compiled{compiler,initial_scheduled,..}=>initial_scheduled+compiler.scheduled_tick_count(),
        }
    }
    fn peak_pending(&self,world:&SparseWorld)->usize {
        match self {
            Self::Interpreted=>world.pending_peak,
            #[cfg(feature = "owned_compiler")]
            Self::Compiled{compiler,..}=>world.pending_peak.max(compiler.peak_pending_ticks()),
        }
    }
    fn name(&self)->&'static str {
        match self {Self::Interpreted=>"interpreted",#[cfg(feature = "owned_compiler")]Self::Compiled{..}=>"compiled_direct"}
    }
    fn metadata(&self)->serde_json::Value {
        match self {
            Self::Interpreted=>serde_json::json!({"compile_seconds":0.0,"publication_seconds":0.0}),
            #[cfg(feature = "owned_compiler")]
            Self::Compiled{compile_seconds,publication_seconds,finalized,domain_chunks,domain_nonempty_sections,..}=>
                serde_json::json!({"compile_seconds":compile_seconds,"publication_seconds":publication_seconds,
                    "finalized_for_snapshot":finalized,"domain_chunks":domain_chunks,
                    "domain_native_sections":domain_chunks*SECTIONS,"domain_nonempty_sections":domain_nonempty_sections,
                    "background":"complete native inert terrain retained in World", "optimize":false,"io_only":false,"update":false}),
        }
    }
}

fn deserialize_trace_outputs<'de,D:serde::Deserializer<'de>>(deserializer:D)
    ->Result<Option<Vec<String>>,D::Error> {
    // Omitted means all outputs; an explicitly present value must be a list,
    // so null cannot silently turn a requested selection into full capture.
    Vec::<String>::deserialize(deserializer).map(Some)
}

fn native_pos(p:[i32;3])->BlockPos {
    assert!((-64..=319).contains(&p[1]),"scenario/native coordinate outside Java height: {p:?}");
    assert!((-29_999_984..=29_999_983).contains(&p[0]) && (-29_999_984..=29_999_983).contains(&p[2]),
            "scenario/native coordinate outside safe Java world border: {p:?}");
    BlockPos::new(p[0],p[1]+Y_OFFSET,p[2])
}

fn validate_scenario(world: &SparseWorld, scenario: &Scenario) -> usize {
    if scenario.backend==Backend::Compiled {
        assert!(cfg!(feature="owned_compiler"),"compiled backend requires a prepared owned engine (--features owned_compiler)");
        for step in &scenario.steps {
            assert!(step.drive.is_empty(),"compiled backend does not support drive topology changes; use actual lever/button blocks");
            for point in &step.use_blocks {
                assert!(matches!(world.get_block(native_pos(*point)),Block::Lever{..}|Block::StoneButton{..}),
                    "compiled use_blocks requires a lever or stone button: {point:?}");
            }
        }
    }
    assert!(!scenario.outputs.is_empty(), "scenario has no observable outputs");
    assert!(!scenario.steps.is_empty(), "scenario has no execution steps");
    assert!(scenario.initial_ticks>0 || scenario.steps.iter().any(|step|step.ticks>0), "scenario executes no ticks");
    let mut pads=HashSet::new();
    for point in scenario.inputs.values() {
        native_pos(*point);
        let pad=native_pos([point[0],point[1],point[2]+1]);
        assert!(pads.insert(pad),"duplicate external input drive pad");
        assert_eq!(world.get_block_raw(pad),0,"external drive pad would overwrite a saved block at {pad:?}");
    }
    for point in scenario.outputs.values() {
        let pos=native_pos(*point);
        assert!(world.chunks.contains_key(&(pos.x.div_euclid(16),pos.z.div_euclid(16))) && world.get_block_raw(pos)!=0,
                "observable output is not a saved non-air block: {point:?}");
    }
    let mut assertions=0;
    for step in &scenario.steps {
        for name in step.drive.keys() {assert!(scenario.inputs.contains_key(name),"unknown input name {name}");}
        for name in step.expect.keys() {assert!(scenario.outputs.contains_key(name),"unknown output name {name}");}
        assertions+=step.expect.len();
        for point in &step.use_blocks {
            let pos=native_pos(*point);
            assert!(world.chunks.contains_key(&(pos.x.div_euclid(16),pos.z.div_euclid(16))), "actuator is outside saved chunks");
            assert!(matches!(world.get_block(pos),Block::Lever{..}|Block::StoneButton{..}|Block::Repeater(_)|Block::Comparator(_)|Block::RedstoneWire(_)),
                    "use_blocks must address an actual supported saved actuator: {point:?}");
        }
    }
    assert!(assertions>0 || (scenario.capture_trace && scenario.steps.iter().any(|step|step.ticks>0)),
            "scenario has neither assertions nor observed tick traces");
    assertions
}

fn trace_points(scenario:&Scenario)->Vec<(&str,BlockPos)> {
    if let Some(names)=&scenario.trace_outputs {
        assert!(scenario.capture_trace,"trace_outputs requires capture_trace=true");
        assert!(!names.is_empty(),"trace_outputs must select at least one declared output");
        let mut seen=HashSet::new();
        names.iter().map(|name| {
            assert!(seen.insert(name.as_str()),"duplicate trace output name {name}");
            let point=scenario.outputs.get(name)
                .unwrap_or_else(||panic!("unknown trace output name {name}"));
            (name.as_str(),native_pos(*point))
        }).collect()
    } else {
        // Keep the existing all-output map, including its empty arrays when
        // capture_trace is disabled. Selection never narrows step.expect.
        scenario.outputs.iter().map(|(name,point)|(name.as_str(),native_pos(*point))).collect()
    }
}

fn powered(world:&SparseWorld,p:BlockPos)->bool {
    match world.get_block(p) {
        Block::RedstoneWire(wire)=>wire.power>0,
        Block::Repeater(rep)=>rep.powered,
        Block::RedstoneLamp{lit}=>lit,
        Block::RedstoneTorch{lit}|Block::RedstoneWallTorch{lit,..}=>lit,
        block=>mchprs_redstone::get_redstone_power(block,world,p,BlockFace::Top)>0,
    }
}

fn verify(world:&SparseWorld,scenario:&Scenario,expected:&HashMap<String,bool>,step:usize,tick:usize) {
    for (name,value) in expected {
        let p=native_pos(*scenario.outputs.get(name).expect("unknown output name"));
        assert_eq!(powered(world,p),*value,"step={step} tick={tick} output={name} block={:?}",world.get_block(p));
    }
}

fn rss_kib(field:&str)->Option<u64> {
    std::fs::read_to_string("/proc/self/status").ok()?.lines()
        .find(|line|line.starts_with(field))?.split_whitespace().nth(1)?.parse().ok()
}

fn progress(phase:&str, count:usize, started:Instant) {
    if std::env::var_os("SHAMA_NATIVE_PROGRESS").is_some() {
        eprintln!("{}",serde_json::json!({"phase":phase,"count":count,
            "elapsed_seconds":started.elapsed().as_secs_f64(),
            "resident_kib":rss_kib("VmRSS:"),"peak_resident_kib":rss_kib("VmHWM:"),
            "address_space_kib":rss_kib("VmSize:")}));
    }
}

fn main() {
    let args:Vec<String>=std::env::args().collect();
    let engine_registry=linked_registry_description();
    if args.len()==2 && args[1]=="--registry" {
        let mut states=Vec::new();
        for id in 0..32768 {
            let block=Block::from_id(id);
            if block.get_id()==id {
                states.push(serde_json::json!({"id":id,"name":block.get_name(),"properties":block.properties(),
                    "solid":block.is_solid(),"cube":block.is_cube(),"transparent":block.is_transparent(),
                    "stone":block.is_stone(),"wood":block.is_wood(),"wool":block.is_wool(),"glass":block.is_glass()}));
            }
        }
        println!("{}",serde_json::json!({"states":states}));
        return;
    }
    let options=parse_run_options(&args);
    let maximum_chunks=options.maximum_chunks;
    let snapshot_path=options.snapshot_path.as_deref();
    let trace_path=options.trace_path.as_deref();
    let started=Instant::now();
    progress("starting",0,started);
    if std::env::var_os("SHAMA_NATIVE_PROGRESS").is_some() {
        eprintln!("{}",serde_json::json!({"phase":"inherited-process-limits",
            "limits":std::fs::read_to_string("/proc/self/limits").ok()}));
    }
    let (reader,world_hasher)=hashing_reader(&args[1]);
    let mut lines=reader.lines();
    let header:Record=serde_json::from_str(&lines.next().expect("missing header").expect("header read")).expect("header JSON");
    let (surface_y,source,uniform_encoding)=match header {
        Record::Header{schema,surface_y,source}=>{
            assert!(schema=="shama-native-anvil-sections-v1" || schema=="shama-native-anvil-sections-v2","unsupported native stream schema");
            (surface_y,source,schema=="shama-native-anvil-sections-v2")
        },
        _=>panic!("first record must be header"),
    };
    let mut world=SparseWorld::new(surface_y,maximum_chunks);
    let mut seen=HashSet::new();
    let mut nonair_total=0u64;
    let mut comparator_count=0;
    let mut uniform_sections=0;
    let mut complete=false;
    for line in lines {
        assert!(!complete,"records after completion marker");
        match serde_json::from_str::<Record>(&line.expect("world stream read")).expect("record JSON") {
            Record::Section{chunk,y,bits,palette,data,nonair}=>{
                register_section(chunk,y,&mut seen);
                let section=native_section(bits,palette,data,nonair);
                world.ensure_chunk(chunk[0],chunk[1]).replace_section((y+4) as usize, section);
                nonair_total+=nonair as u64;
            },
            Record::UniformSection{chunk,y,state,nonair}=>{
                assert!(uniform_encoding,"uniform sections require the v2 native stream schema");
                register_section(chunk,y,&mut seen);
                let section=uniform_native_section(state,nonair);
                world.ensure_chunk(chunk[0],chunk[1]).replace_section((y+4) as usize, section);
                nonair_total+=nonair as u64;
                uniform_sections+=1;
            },
            Record::Comparator{pos,output_strength}=>{
                assert!(output_strength<=15);
                let p=native_pos(pos);
                assert!(matches!(world.get_block(p),Block::Comparator(_)),"entity without native comparator");
                assert!(world.get_block_entity(p).is_none(),"duplicate block entity");
                world.set_block_entity(p,BlockEntity::Comparator{output_strength});
                comparator_count+=1;
            },
            Record::Complete{chunks,sections,nonair,comparators}=>{
                assert_eq!(world.chunks.len(),chunks);
                assert_eq!(seen.len(),sections);
                assert!(chunks>0,"empty source is not a runtime fixture");
                assert_eq!(sections,chunks*SECTIONS,"every native chunk must include all 24 height sections");
                assert_eq!(nonair_total,nonair);
                assert_eq!(comparator_count,comparators);
                complete=true;
            },
            Record::Header{..}=>panic!("duplicate header"),
        }
        if seen.len()%16384==0 {progress("importing-sections",seen.len(),started);}
    }
    assert!(complete,"truncated import: missing completion marker");
    let imported_stream_sha256=finish_hash(world_hasher);
    let (scenario_reader,scenario_hasher)=hashing_reader(&args[2]);
    let scenario:Scenario=serde_json::from_reader(scenario_reader).expect("scenario JSON");
    let scenario_sha256=finish_hash(scenario_hasher);
    let assertions=validate_scenario(&world,&scenario);
    let mut trace_points=trace_points(&scenario);
    let stream_samples=trace_path.map(|_| {
        assert!(scenario.capture_trace,"--trace-jsonl requires capture_trace=true");
        assert!(source.is_object() && !source.as_object().unwrap().is_empty(),"streamed trace requires native source provenance");
        let count=scenario.steps.iter().fold(0usize,|count,step|count.checked_add(step.ticks).expect("trace tick count overflow"));
        assert!(count>0,"streamed trace has no observed scenario ticks");
        scenario.initial_ticks.checked_add(count).expect("trace total tick count overflow");
        if scenario.trace_outputs.is_none() {trace_points.sort_unstable_by(|a,b|a.0.cmp(b.0));}
        count
    });
    let loaded=Instant::now();
    progress("import-complete",seen.len(),started);
    let loaded_chunks=world.chunks.len();
    let palette_data_bytes:usize=world.chunks.values()
        .map(|chunk| (0..chunk.section_count()).map(|index| chunk.section(index).palette_data_bytes()).sum::<usize>()).sum();
    let mut sections:Vec<_>=seen.into_iter().collect();
    sections.sort_unstable();
    // Initialize every non-air block actually decoded from the saved world;
    // no chunk is unloaded or paused, regardless of console/player distance.
    let mut initialized=0u64;
    for (cx,sy,cz) in sections {
        if world.chunks[&(cx,cz)].section((sy+4) as usize).block_count()==0 {continue;}
        for index in 0..4096 {
            let p=BlockPos::new(cx*16+(index&15), (sy+4)*16+(index>>8),cz*16+((index>>4)&15));
            if world.get_block_raw(p)!=0 {
                mchprs_redstone::update(world.get_block(p),&mut world,p);
                mchprs_redstone::update_surrounding_blocks(&mut world,p);
                initialized+=1;
                if initialized%1_000_000==0 {progress("initializing-blocks",initialized as usize,started);}
            }
        }
    }
    assert_eq!(initialized,nonair_total);
    let initialized_at=Instant::now();
    progress("initialization-complete",initialized as usize,started);
    let needs_block_entities=comparator_count>0 && scenario.outputs.values().any(|p| {
        let block=world.get_block(native_pos(*p)); block.is_solid() || matches!(block,Block::Comparator(_))
    });
    let mut runtime=Runtime::new(&mut world,scenario.backend);
    let mut trace_stream=trace_path.map(|path| {
        if scenario.backend==Backend::Compiled {
            assert!(option_env!("SHAMA_SPARSE_RUNTIME_SOURCE_SHA256").is_some(),"streamed compiled trace requires prepared runtime source provenance");
        }
        let header=serde_json::json!({"kind":"header","schema":TRACE_SCHEMA,"encoding":"lsb0-hex",
            "source":source,"imported_stream_sha256":imported_stream_sha256,"scenario_sha256":scenario_sha256,
            "runner_source_sha256":trace_source_sha256(),"runner_source_kind":"named-sparse-harness-v1",
            "engine_revision":"f9e10d2572116bf5dcb9a36a305f28e40641a61a",
            "engine_registry":engine_registry,"engine_registry_patch_sha256":option_env!("SHAMA_TERRAIN_PATCH_SHA256"),
            "owned_compiler_patch_sha256":if cfg!(feature="owned_compiler") {option_env!("SHAMA_COMPILER_PATCH_SHA256")} else {None},
            "owned_sparse_runtime_source_sha256":option_env!("SHAMA_SPARSE_RUNTIME_SOURCE_SHA256"),
            "requested_backend":scenario.backend,"backend":runtime.name(),"native_to_runtime_translation_y":Y_OFFSET,
            "trace_mode":if scenario.trace_outputs.is_some() {"selected"} else {"all"},
            "declared_outputs":scenario.outputs.len(),"initial_ticks":scenario.initial_ticks,"sample_count":stream_samples.unwrap(),
            "contacts":trace_points.iter().map(|(name,p)|serde_json::json!({"name":name,"pos":[p.x,p.y-Y_OFFSET,p.z]})).collect::<Vec<_>>()});
        TraceWriter::new(path,header)
    });
    let execution_started=Instant::now();
    for _ in 0..scenario.initial_ticks {runtime.tick(&mut world);}
    let mut ticks=scenario.initial_ticks;
    let mut traces:HashMap<String,Vec<bool>>=if trace_stream.is_none() {
        trace_points.iter().map(|(name,_)|((*name).to_string(),Vec::new())).collect()
    } else {HashMap::new()};
    for (index,step) in scenario.steps.iter().enumerate() {
        for (name,value) in &step.drive {
            let p=native_pos(*scenario.inputs.get(name).expect("unknown input name")).offset(BlockFace::South);
            assert!(matches!(world.get_block(p),Block::Air|Block::RedstoneBlock), "external drive pad acquired an unexpected block");
            world.set_block(p,if *value {Block::RedstoneBlock} else {Block::Air});
            mchprs_redstone::update_surrounding_blocks(&mut world,p);
        }
        for p in &step.use_blocks {
            let pos=native_pos(*p);
            runtime.use_block(&mut world,pos);
        }
        for offset in 0..step.ticks {
            runtime.tick(&mut world);ticks+=1;
            if scenario.capture_trace || step.continuous { runtime.publish_observations(&mut world,needs_block_entities); }
            if scenario.capture_trace {
                // Read only selected trace coordinates. Full memory-bit
                // assertions below still use the complete scenario output map.
                if let Some(writer)=trace_stream.as_mut() {
                    writer.sample(ticks,trace_points.iter().map(|(_,p)|powered(&world,*p)));
                } else {
                    for (name,p) in &trace_points {traces.get_mut(*name).unwrap().push(powered(&world,*p));}
                }
            }
            if step.continuous {verify(&world,&scenario,&step.expect,index,offset);}
        }
        if !step.expect.is_empty() {runtime.publish_observations(&mut world,needs_block_entities);}
        verify(&world,&scenario,&step.expect,index,step.ticks);
        progress("scenario-step-complete",index+1,started);
    }
    let execution_seconds = execution_started.elapsed().as_secs_f64();
    if snapshot_path.is_some() {runtime.prepare_snapshot(&mut world);}
    let scheduled_total=runtime.scheduled_total(&world);
    let snapshot_report = snapshot_path.map(|path| snapshot::save(&world, path, surface_y, &source,
        &imported_stream_sha256, &scenario_sha256, ticks, runtime.name(), scheduled_total));
    let trace_report=trace_stream.map(|writer|writer.finish(serde_json::json!({
        "backend":runtime.name(),"pending_ticks_after_scenario":runtime.pending_count(&world),
        "has_pending_ticks_after_scenario":runtime.has_pending_ticks(&world),
        "scheduled_ticks_total":scheduled_total,"peak_pending_ticks":runtime.peak_pending(&world),
        "compiler":runtime.metadata(),"snapshot_requested":snapshot_path.is_some()})));
    let mut report=serde_json::json!({
        "kind":"streamed-native-anvil-sparse-mchprs-runtime","status":if assertions>0 {"passed"} else {"executed-trace-only"},
        "assertions":assertions,"imported_stream_sha256":imported_stream_sha256,"scenario_sha256":scenario_sha256,
        "engine_revision":"f9e10d2572116bf5dcb9a36a305f28e40641a61a",
        "engine_registry":engine_registry,
        "engine_registry_patch_sha256":option_env!("SHAMA_TERRAIN_PATCH_SHA256"),
        "source":source,"complete_machine_runtime_verified":false,
        "loading":"every decoded chunk remains loaded and every scheduled tick is processed; no player radius or unloading",
        "native_to_runtime_translation_y":Y_OFFSET,"loaded_chunks":loaded_chunks,
        "uniform_sections":uniform_sections,
        "chunks_after_drives":world.chunks.len(),"decoded_nonair_blocks":nonair_total,
        "initialized_nonair_blocks":initialized,"paletted_storage_bytes_before_updates":palette_data_bytes,
        "comparator_entities":comparator_count,"steps":scenario.steps.len(),"ticks":ticks,
        "backend":runtime.name(),"requested_backend":scenario.backend,
        "owned_compiler_patch_sha256":if cfg!(feature="owned_compiler") {option_env!("SHAMA_COMPILER_PATCH_SHA256")} else {None},
        "owned_sparse_runtime_source_sha256":option_env!("SHAMA_SPARSE_RUNTIME_SOURCE_SHA256"),
        "compiler":runtime.metadata(),
        "scheduled_ticks_total":scheduled_total,"peak_pending_ticks":runtime.peak_pending(&world),
        "pending_ticks_after_scenario":runtime.pending_count(&world),
        "has_pending_ticks_after_scenario":runtime.has_pending_ticks(&world),"snapshot":snapshot_report,
        "import_seconds":loaded.duration_since(started).as_secs_f64(),
        "initialization_seconds":initialized_at.duration_since(loaded).as_secs_f64(),
        "runtime_seconds":execution_seconds,
        "peak_rss_kib":null,
        "memory_sample_scope":"process high-water mark after report assembly, before stdout serialization; external process measurement may be higher",
        "trace_capture":{
            "mode":if !scenario.capture_trace {"disabled"} else if scenario.trace_outputs.is_some() {"selected"} else {"all"},
            "declared_outputs":scenario.outputs.len(),
            "traced_outputs":if scenario.capture_trace {trace_points.len()} else {0},
            "samples_per_output":if scenario.capture_trace {ticks-scenario.initial_ticks} else {0}
        },
        "traces":traces
    });
    if let Some(trace)=trace_report {
        report["trace_jsonl"]=trace;
        report["trace_capture"]["storage"]=serde_json::json!("jsonl");
    }
    report["peak_rss_kib"]=serde_json::json!(rss_kib("VmHWM:"));
    progress("report-assembled",ticks,started);
    println!("{}",report);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn trace_arguments_preserve_legacy_forms_and_reject_duplicate_outputs() {
        let parse=|tail:&[&str]| {
            let mut args=vec!["runner".to_string(),"world".to_string(),"scenario".to_string()];
            args.extend(tail.iter().map(|s|s.to_string()));parse_run_options(&args)
        };
        let plain=parse(&[]);assert_eq!(plain.maximum_chunks,100_000);
        assert!(plain.snapshot_path.is_none() && plain.trace_path.is_none());
        let selected=parse(&["4","--trace-jsonl","trace","--snapshot","snapshot"]);
        assert_eq!(selected.maximum_chunks,4);
        assert_eq!(selected.trace_path.as_deref(),Some("trace"));
        assert_eq!(selected.snapshot_path.as_deref(),Some("snapshot"));
        assert_eq!(parse(&["--snapshot","snapshot"]).snapshot_path.as_deref(),Some("snapshot"));
        for tail in [vec!["--trace-jsonl"],vec!["--trace-jsonl","one","--trace-jsonl","two"],vec!["--unknown","file"]] {
            assert!(std::panic::catch_unwind(||parse(&tail)).is_err());
        }
    }

    #[test]
    fn trace_writer_packs_every_contact_and_tick_and_never_overwrites() {
        let directory=std::env::temp_dir().join(format!("shama-trace-writer-{}-{}",std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        std::fs::create_dir(&directory).unwrap();
        let path=directory.join("trace.jsonl");
        let header=serde_json::json!({"kind":"header","schema":TRACE_SCHEMA,"initial_ticks":2,
            "sample_count":3,"backend":"interpreted","contacts":(0..9).map(|i|
                serde_json::json!({"name":format!("q{i}"),"pos":[1,0,i]})).collect::<Vec<_>>()});
        let mut writer=TraceWriter::new(path.to_str().unwrap(),header);
        writer.sample(3,(0..9).map(|i|i==0 || i==8));
        writer.sample(4,(0..9).map(|i|i==1));
        writer.sample(5,(0..9).map(|_|true));
        assert_eq!(writer.bits.len(),2);
        let summary=writer.finish(serde_json::json!({"backend":"interpreted"}));
        let data=std::fs::read(&path).unwrap();
        let rows:Vec<serde_json::Value>=std::str::from_utf8(&data).unwrap().lines()
            .map(|line|serde_json::from_str(line).unwrap()).collect();
        assert_eq!(rows.len(),5);
        assert_eq!(rows[1]["bits"],"0101");assert_eq!(rows[2]["bits"],"0200");assert_eq!(rows[3]["bits"],"ff01");
        assert_eq!(rows[4]["samples"],3);assert_eq!(rows[4]["contacts"],9);
        assert_eq!(rows[4]["observations"],27);assert_eq!(rows[4]["ticks"],5);
        assert_eq!(summary["bytes"],data.len());assert_eq!(summary["schema"],TRACE_SCHEMA);
        let (reader,hasher)=hashing_reader(path.to_str().unwrap());
        let mut reader=reader;std::io::copy(&mut reader,&mut std::io::sink()).unwrap();drop(reader);
        assert_eq!(summary["sha256"],finish_hash(hasher));
        assert!(std::panic::catch_unwind(||TraceWriter::new(path.to_str().unwrap(),rows[0].clone())).is_err());
        assert_eq!(std::fs::read(&path).unwrap(),data);
        let unfinished=directory.join("incomplete.jsonl");
        {let mut writer=TraceWriter::new(unfinished.to_str().unwrap(),rows[0].clone());
         writer.sample(3,(0..9).map(|_|false));}
        let incomplete=std::fs::read_to_string(&unfinished).unwrap();
        assert_eq!(incomplete.lines().count(),2);assert!(!incomplete.contains("\"kind\":\"complete\""));
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn snapshot_reads_current_state_before_and_after_chunk_materialization() {
        let mut world=SparseWorld::new(None,4);
        let pos=native_pos([1,0,1]);
        let lamp=native_pos([2,0,1]);
        world.set_block(pos,Block::from_name("minecraft:comparator").unwrap());
        world.set_block_entity(pos,BlockEntity::Comparator{output_strength:11});
        world.set_block(lamp,Block::RedstoneLamp{lit:false});
        let directory=std::env::temp_dir().join(format!("shama-lazy-snapshot-{}",std::process::id()));
        std::fs::create_dir(&directory).expect("new snapshot test directory");
        let first=directory.join("before.jsonl");
        let second=directory.join("materialized.jsonl");
        let third=directory.join("mutated.jsonl");
        let source=serde_json::json!({"case":"exact lazy storage compatibility"});
        let hash="a".repeat(64);
        snapshot::save(&world,first.to_str().unwrap(),None,&source,&hash,&hash,0,"interpreted",world.scheduled_total);
        world.get_chunk(0,0).unwrap();
        snapshot::save(&world,second.to_str().unwrap(),None,&source,&hash,&hash,0,"interpreted",world.scheduled_total);
        assert_eq!(std::fs::read(&first).unwrap(),std::fs::read(&second).unwrap());
        let chunk=world.get_chunk_mut(0,0).unwrap();
        chunk.set_block(2,64,1,Block::RedstoneLamp{lit:true}.get_id());
        chunk.set_block_entity(BlockPos::new(1,64,1),BlockEntity::Comparator{output_strength:5});
        assert_eq!(world.get_block(lamp),Block::RedstoneLamp{lit:true});
        assert!(matches!(world.get_block_entity(pos),Some(BlockEntity::Comparator{output_strength:5})));
        snapshot::save(&world,third.to_str().unwrap(),None,&source,&hash,&hash,0,"interpreted",world.scheduled_total);
        assert_ne!(std::fs::read(&second).unwrap(),std::fs::read(&third).unwrap());
        let text=std::fs::read_to_string(&third).unwrap();
        let records:Vec<serde_json::Value>=text.lines().map(|line|serde_json::from_str(line).unwrap()).collect();
        assert!(records.iter().any(|row|row["kind"]=="comparator" && row["output_strength"]==5));
        assert_eq!(records.last().unwrap()["sections"],24);
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn uniform_sections_expand_to_every_exact_native_state() {
        for block in [Block::Air,Block::Stone,Block::RedstoneLamp{lit:true}] {
            let state=State{name:block.get_name().to_string(),properties:block.properties().into_iter().map(|(k,v)|(k.to_string(),v)).collect()};
            let nonair=if block==Block::Air {0} else {4096};
            let section=uniform_native_section(state,nonair);
            for index in 0..4096 {
                assert_eq!(section.get_block(index&15,index>>8,(index>>4)&15),block.get_id());
            }
            assert_eq!(section.block_count(),nonair);
        }
    }

    #[test]
    fn wide_native_palette_preserves_every_state_when_engine_uses_direct_ids() {
        let ids:Vec<u32>=(0..32768).filter(|id|Block::from_id(*id).get_id()==*id).take(300).collect();
        assert_eq!(ids.len(),300);
        for count in [15usize,257,300] {
            let bits=if count<=16 {4} else {9};
            let per_long=64/bits;
            let mut data=vec![0u64;4096usize.div_ceil(per_long)];
            let mut expected=Vec::new();
            for index in 0..4096 {
                let value=(index*137+11)%count;
                data[index/per_long]|=(value as u64)<<((index%per_long)*bits);
                expected.push(ids[value]);
            }
            let palette=ids[..count].iter().map(|id| {
                let block=Block::from_id(*id);
                State{name:block.get_name().to_string(),properties:block.properties().into_iter().map(|(k,v)|(k.to_string(),v)).collect()}
            }).collect();
            let nonair=expected.iter().filter(|id|**id!=0).count() as u32;
            let section=native_section(bits as u8,palette,data,nonair);
            for (index,id) in expected.into_iter().enumerate() {
                assert_eq!(section.get_block((index&15) as u32,(index>>8) as u32,((index>>4)&15) as u32),id);
            }
        }
    }
    #[test]
    fn registry_report_matches_the_always_linked_native_terrain() {
        // This assertion runs with default features, no default features, and
        // explicitly compiled/no-default builds against the actually linked crate.
        if Block::from_name("minecraft:bedrock").is_none() {
            assert_eq!(linked_registry_description(),"unmodified pinned registry");
            for name in ["minecraft:bedrock","minecraft:dirt","minecraft:grass_block"] {assert!(Block::from_name(name).is_none());}
            return;
        }
        let expected=if Block::from_name("minecraft:tinted_glass").is_some() {
            "pinned registry plus native terrain and tinted glass"
        } else {
            "pinned registry plus explicit native bedrock/dirt/grass states"
        };
        assert_eq!(linked_registry_description(),expected);
        for (name,id) in [("minecraft:bedrock",79),("minecraft:dirt",10),("minecraft:grass_block",9)] {
            let block=Block::from_name(name).expect("linked terrain registry");
            assert_eq!(block.get_name(),name);
            assert_eq!(block.get_id(),id);
            assert_eq!(Block::from_id(id),block);
            assert!(block.is_solid() && block.is_cube());
        }
        let mut snowy=Block::from_name("minecraft:grass_block").unwrap();
        snowy.set_properties([("snowy","true")].into_iter().collect());
        assert_eq!(snowy.get_id(),8);
        assert_eq!(Block::from_id(8),snowy);
    }

    #[test]
    fn backend_selection_defaults_and_rejects_unknown_or_null_modes() {
        let base=serde_json::json!({"outputs":{},"initial_ticks":0,"steps":[]});
        let parsed:Scenario=serde_json::from_value(base.clone()).unwrap();assert_eq!(parsed.backend,Backend::Interpreted);
        for mode in [serde_json::json!("direct"),serde_json::Value::Null,serde_json::json!(42)] {
            let mut value=base.clone();value["backend"]=mode;assert!(serde_json::from_value::<Scenario>(value).is_err());
        }
    }
    #[cfg(not(feature="owned_compiler"))]
    #[test]
    #[should_panic(expected="compiled backend requires a prepared owned engine (--features owned_compiler)")]
    fn compiled_request_fails_without_feature() {Runtime::new(&mut SparseWorld::new(None,1),Backend::Compiled);}

    #[cfg(feature="owned_compiler")]
    #[test]
    fn complete_sparse_domain_keeps_native_height_terrain_holes_and_authoritative_mutations() {
        let mut world=SparseWorld::new(Some(-63),8);
        world.ensure_chunk(-2,1);world.ensure_chunk(20,-7);
        let top=native_pos([-17,319,17]);world.set_block(top,Block::RedstoneLamp{lit:false});
        let domain=world.complete_compile_domain();
        assert_eq!(domain.bounds,(BlockPos::new(-32,0,-112),BlockPos::new(335,383,31)));
        assert_eq!(domain.sections,vec![SparseSection{chunk_x:-2,section_y:0,chunk_z:1},
            SparseSection{chunk_x:-2,section_y:23,chunk_z:1},SparseSection{chunk_x:20,section_y:0,chunk_z:-7}]);
        assert!(world.chunks.values().all(|c|c.section_count()==24 && !c.is_materialized()));
        assert_eq!(world.get_block(native_pos([0,-64,0])).get_name(),"minecraft:bedrock");
        assert!(!world.chunks.contains_key(&(0,0)));
        let mut runtime=Runtime::new(&mut world,Backend::Compiled);
        assert_eq!(world.chunks.len(),2);assert!(world.chunks.values().all(|c|!c.is_materialized()));
        assert!(!runtime.has_pending_ticks(&world));runtime.prepare_snapshot(&mut world);
        assert_eq!(world.chunks.len(),2);assert_eq!(world.get_block(top),Block::RedstoneLamp{lit:false});
        world.get_chunk_mut(20,-7).unwrap().set_block(0,383,0,Block::Stone.get_id());
        assert!(world.complete_compile_domain().sections.contains(&SparseSection{chunk_x:20,section_y:23,chunk_z:-7}));
    }
    #[cfg(feature="owned_compiler")]
    #[test]
    #[should_panic(expected="uncompiled non-terrain block")]
    fn sparse_domain_refuses_an_active_background() {
        let mut world=SparseWorld::new(None,1);world.ensure_chunk(0,0);
        world.background.set_block(0,1,0,Block::Lever{face:mchprs_blocks::blocks::LeverFace::Floor,facing:mchprs_blocks::BlockDirection::West,powered:true}.get_id());
        world.complete_compile_domain();
    }
    #[cfg(feature="owned_compiler")]
    #[test]
    #[should_panic(expected="incomplete native height inventory")]
    fn sparse_domain_refuses_missing_height_sections() {
        let mut world=SparseWorld::new(None,1);world.chunks.insert((0,0),StoredChunk::empty(0,0,23));world.complete_compile_domain();
    }
    #[cfg(feature="owned_compiler")]
    #[test]
    #[should_panic(expected="active backend")]
    fn compiled_snapshot_refuses_real_pending_work_despite_empty_interpreted_queue() {
        let mut world=SparseWorld::new(None,1);let p=native_pos([1,-60,1]);
        world.set_block(p,Block::StoneButton{face:mchprs_blocks::blocks::LeverFace::Floor,facing:mchprs_blocks::BlockDirection::West,powered:false});
        let mut runtime=Runtime::new(&mut world,Backend::Compiled);runtime.use_block(&mut world,p);
        assert!(world.pending.is_empty());assert_eq!(runtime.pending_count(&world),1);runtime.prepare_snapshot(&mut world);
    }
    #[cfg(feature="owned_compiler")]
    #[test]
    fn actual_saved_lever_button_traces_match_at_negative_and_top_native_height() {
        use mchprs_blocks::{BlockDirection,blocks::LeverFace};
        let lever=native_pos([-17,-63,-17]);let button=native_pos([17,319,-17]);let wire=lever.offset(BlockFace::East);
        let mut all=Vec::new();
        for backend in [Backend::Interpreted,Backend::Compiled] {
            let mut world=SparseWorld::new(Some(-63),8);
            let placements=[(lever,Block::Lever{face:LeverFace::Floor,facing:BlockDirection::South,powered:false}),
                (wire,Block::RedstoneWire(Default::default())),
                (button,Block::StoneButton{face:LeverFace::Floor,facing:BlockDirection::West,powered:false}),
                (button.offset(BlockFace::Bottom),Block::Stone)];
            for (p,b) in placements {world.set_block(p,b);}
            for (p,_) in placements {mchprs_redstone::update(world.get_block(p),&mut world,p);mchprs_redstone::update_surrounding_blocks(&mut world,p);}
            let mut runtime=Runtime::new(&mut world,backend);runtime.use_block(&mut world,lever);runtime.use_block(&mut world,button);
            let mut trace=Vec::new();
            for tick in 1..=22 {
                if tick==4 {runtime.use_block(&mut world,button);runtime.use_block(&mut world,lever);}
                if tick==12 {runtime.use_block(&mut world,button);}
                runtime.tick(&mut world);
                trace.push((world.get_block(lever),world.get_block(button),world.get_block(wire),runtime.pending_count(&world)));
            }
            assert!(!runtime.has_pending_ticks(&world));runtime.prepare_snapshot(&mut world);
            all.push(trace);
        }
        assert_eq!(all[0],all[1]);
    }
    #[cfg(feature = "owned_compiler")]
    #[test]
    fn comparator_publication_preserves_strength_only_transitions_and_native_tick_delays() {
        use mchprs_blocks::block_entities::BlockEntity;
        use mchprs_blocks::{BlockDirection,blocks::LeverFace};

        fn strength(world: &SparseWorld, point: BlockPos) -> u8 {
            match world.get_block_entity(point) {
                Some(BlockEntity::Comparator { output_strength }) => *output_strength,
                other => panic!("missing published comparator state: {other:?}"),
            }
        }

        let comparator = BlockPos::new(16, 16, 16);
        let strong = BlockPos::new(17, 16, 17);
        let button = BlockPos::new(20, 16, 20);
        let lever = Block::Lever { face: LeverFace::Floor, facing: BlockDirection::South, powered: false };
        for backend in [Backend::Interpreted,Backend::Compiled] {
            let mut world = SparseWorld::new(None,64);
            let mut comparator_block = Block::from_name("minecraft:comparator").unwrap();
            comparator_block.set_properties([("facing", "south")].into_iter().collect());
            let mut blocks = vec![
                (comparator, comparator_block), (comparator.offset(BlockFace::North), Block::Stone),
                (strong, lever),
                (button, Block::StoneButton { face: LeverFace::Floor, facing: BlockDirection::South, powered: false }),
                (BlockPos::new(16, 16, 26), Block::RedstoneBlock),
            ];
            // A permanent strength-seven rear input remains powered when the
            // adjacent lever stops overriding it with strength fifteen.
            for z in 17..=25 {
                blocks.push((BlockPos::new(16, 16, z), Block::RedstoneWire(Default::default())));
            }
            let mut repeaters = Vec::new();
            for delay in 1..=4 {
                let point = BlockPos::new(20 + delay * 4, 16, 24);
                let input = point.offset(BlockFace::South);
                let mut block = Block::from_name("minecraft:repeater").unwrap();
                let delay_string = delay.to_string();
                block.set_properties([("facing", "south"), ("delay", delay_string.as_str())].into_iter().collect());
                blocks.extend([(point, block), (input, lever)]);
                repeaters.push((point, input, delay));
            }
            let mut positions = Vec::new();
            for (point, block) in blocks {
                world.set_block(point, block);
                world.set_block(point.offset(BlockFace::Bottom), Block::Stone);
                positions.extend([point, point.offset(BlockFace::Bottom)]);
            }
            for point in positions {
                mchprs_redstone::update(world.get_block(point), &mut world, point);
                mchprs_redstone::update_surrounding_blocks(&mut world, point);
            }
            let mut runtime = Runtime::new(&mut world, backend);
            for _ in 0..2 { runtime.tick(&mut world); }
            runtime.publish_observations(&mut world, true);
            assert_eq!(strength(&world, comparator), 7);
            runtime.use_block(&mut world, strong);
            runtime.use_block(&mut world, button);
            for (_, input, _) in &repeaters { runtime.use_block(&mut world, *input); }
            runtime.publish_observations(&mut world, true);
            // Zero-tick observation must retain the old strength and every
            // comparator/repeater/button tick that is still pending.
            assert_eq!(strength(&world, comparator), 7);
            assert!(runtime.has_pending_ticks(&world));
            for elapsed in 1..=10 {
                runtime.tick(&mut world);
                runtime.publish_observations(&mut world, true);
                assert_eq!(strength(&world, comparator), if elapsed == 1 { 15 } else { 7 });
                assert!(powered(&world, comparator.offset(BlockFace::North)));
                for (point, _, delay) in &repeaters {
                    assert_eq!(powered(&world, *point), elapsed >= *delay);
                }
                assert_eq!(powered(&world, button), elapsed < 10);
                if elapsed == 1 {
                    runtime.use_block(&mut world, strong);
                    runtime.publish_observations(&mut world, true);
                    assert_eq!(strength(&world, comparator), 15);
                }
            }
            assert!(!runtime.has_pending_ticks(&world));
        }
    }


}
