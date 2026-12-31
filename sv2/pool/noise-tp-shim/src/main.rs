// noise-tp-shim: terminates the pool's Noise connection using SRI's own
// network_helpers, and forwards decrypted TDP frames to the Python bridge
// over a plaintext localhost socket. SRI does the crypto; the bridge does BCH.
//
// pool_sv2  --Noise-->  [shim :8442]  --plaintext frames-->  [python bridge :8443]
//
// The shim is deliberately dumb: it never parses TDP semantics. It moves
// already-decrypted SV2 frame bytes both directions. All template logic,
// coinbase reconstruction, and submitblock stay in the verified Python bridge.
//
// Built against the stratum-apps crate of the SRI release the pool uses, and
// its re-exported stratum_core, so the Noise and framing code always match the
// pool's. (sv2-apps v0.9: read_frame hands back the frame's serialized bytes
// and write_frame takes any EncodableFrame, so no message parsing is needed.)
//
// sv2-apps v0.10: whoever opens a Noise connection must know the other side's
// authority key, the pool included (public_key in its config), and a server
// shows a static key with a certificate it was issued instead of signing one
// for each connection. The shim shows the pool the very file the pool shows
// its miners: the entrypoint issues it from the app's one authority key.

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

use stratum_apps::key_utils::Secp256k1PublicKey;
use stratum_apps::network_helpers::{accept_noise_connection, ResponderCredentials};
use stratum_apps::stratum_core::framing_sv2::framing::SerializedFrame;

const POOL_LISTEN: &str = "0.0.0.0:8442"; // pool connects here (Noise)
// BRIDGE_ADDR from env
// SV2 frame header: extension_type u16, msg_type u8, msg_length u24 (LE)
const HEADER_LEN: usize = 6;

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let pub_s = std::env::var("SHIM_AUTH_PUB").expect("SHIM_AUTH_PUB not set");
    let pub_key: Secp256k1PublicKey = pub_s.parse().expect("bad pub key");
    // read before every handshake, so a renewed certificate needs no restart
    let credentials = ResponderCredentials::File {
        path: std::env::var("SHIM_STATIC_KEY").expect("SHIM_STATIC_KEY not set").into(),
        authority_public_key: Some(pub_key),
    };
    if let Err(e) = credentials.check().await {
        eprintln!("[shim] the static key and certificate cannot be used: {e:?}");
    }

    let listener = TcpListener::bind(POOL_LISTEN).await?;
    eprintln!("[shim] Noise TP listening on {POOL_LISTEN}");

    loop {
        let (pool_sock, peer) = listener.accept().await?;
        eprintln!("[shim] pool connected from {peer}");
        let credentials = credentials.clone();
        tokio::spawn(async move {
            if let Err(e) = handle(pool_sock, credentials).await {
                eprintln!("[shim] session ended: {e:?}");
            }
        });
    }
}

async fn handle(
    pool_sock: TcpStream,
    credentials: ResponderCredentials,
) -> Result<(), Box<dyn std::error::Error>> {
    // 1. Noise handshake with the pool, using SRI's tested responder
    let noise = accept_noise_connection(pool_sock, &credentials)
        .await
        .map_err(|e| format!("noise handshake failed: {e:?}"))?;
    let (mut nrd, mut nwr) = noise.into_split();
    eprintln!("[shim] Noise handshake complete");

    // 2. plaintext frame link to the python bridge
    let bridge_addr =
        std::env::var("BRIDGE_ADDR").unwrap_or_else(|_| "127.0.0.1:8443".to_string());
    let bridge = TcpStream::connect(&bridge_addr).await?;
    let (mut brd, mut bwr) = bridge.into_split();

    // pool -> bridge: the decrypted frame is already standard SV2 wire bytes
    // (6-byte header + payload), exactly what the Python bridge speaks
    let mut up = tokio::spawn(async move {
        loop {
            let frame = match nrd.read_frame().await {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("[shim] pool side closed: {e:?}");
                    break;
                }
            };
            if bwr.write_all(frame.as_bytes()).await.is_err() {
                break;
            }
        }
    });

    // bridge -> pool: read one self-delimiting frame, encrypt via Noise, send
    let mut down = tokio::spawn(async move {
        loop {
            let mut hdr = [0u8; HEADER_LEN];
            if brd.read_exact(&mut hdr).await.is_err() {
                break;
            }
            let plen = (hdr[3] as usize) | ((hdr[4] as usize) << 8) | ((hdr[5] as usize) << 16);
            let mut full = hdr.to_vec();
            full.resize(HEADER_LEN + plen, 0);
            if plen > 0 && brd.read_exact(&mut full[HEADER_LEN..]).await.is_err() {
                break;
            }
            let frame = match SerializedFrame::from_bytes(full) {
                Ok(f) => f,
                Err(e) => {
                    eprintln!("[shim] bridge sent a malformed frame: {e:?}");
                    break;
                }
            };
            if nwr.write_frame(frame).await.is_err() {
                break;
            }
        }
    });

    // either side closing ends the session, so the pool reconnects cleanly
    // instead of talking to a half-open link
    tokio::select! {
        _ = &mut up => {}
        _ = &mut down => {}
    }
    up.abort();
    down.abort();
    Ok(())
}
