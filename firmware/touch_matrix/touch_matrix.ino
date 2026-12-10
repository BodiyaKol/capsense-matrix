/*
  touch_matrix.ino — mutual-capacitance touch matrix scanner
  (Arduino Uno + CD74HC154E decoder).

  The Arduino only scans the nodes and sends RAW averaged ADC values.
  All processing (baseline, Δ, coordinates) happens on the computer (viewer/).

  Wiring (do not change):
    D3  (OC2B, Timer2) -> decoder pin 18 (G1): 4 MHz square wave
    D4..D7 (PD4..PD7)  -> address inputs A0..A3 (pins 23, 22, 21, 20)
    Y0..Y5 (pins 1..6) -> rows R1..R6 (transmitters)
    A0..A5             -> columns C1..C6 (receivers), each through 100 kΩ to GND

  Protocol (Serial 115200, text, one line = one message):
    F,<frame_ms>,v00,v01,...      frame: frame_ms = millis() at the start of the frame,
                                  then NR*NC values 0..1023, row by row
    I,<NR>,<NC>,<avg>,<delay_us>  info (in reply to 'i', 'a', 'd' and at startup)
    # ...                         comment (the computer may ignore it)

  Commands from the computer (terminate with a newline '\n'):
    a<number>  number of averages per node (1..64)
    d<number>  delay after switching rows, µs (0..10000)
    p          pause / resume sending frames
    i          send the info line
*/

#include <util/atomic.h>

// ---------- Matrix size: change it here ----------
const uint8_t NR = 6;   // rows (TX), decoder outputs Y0..Y(NR-1), max 16
const uint8_t NC = 6;   // columns (RX), pins from the COL_PINS list

// Column pins. The Uno only has A0..A5, so NC > 6 is impossible on the Uno
// (8x8 needs a board with more analog inputs, e.g. the Nano has A6, A7).
const uint8_t COL_PINS[] = {A0, A1, A2, A3, A4, A5};

static_assert(NR >= 1 && NR <= 16, "NR must be 1..16 (4 decoder address bits)");
static_assert(sizeof(COL_PINS) >= NC, "Add pins to COL_PINS for all NC columns");

// ---------- Default parameters ----------
const uint32_t BAUD = 115200;
uint8_t  avgCount = 8;     // averages per node
uint16_t settleUs = 30;    // delay after switching rows, µs
bool     paused   = false;

// ---------- 4 MHz carrier on D3 ----------
// Timer2, Fast PWM mode 7 (TOP = OCR2A). 16 MHz / (OCR2A+1) = 16/4 = 4 MHz.
// Output OC2B (D3) is non-inverting: the high level lasts OCR2B+1 clock cycles.
// OCR2B = 1 -> 2 cycles out of 4 = 50 % duty cycle (in the original sketch OCR2B = 0 gave
// only one 62.5 ns cycle — a very narrow pulse with a weaker 4 MHz fundamental).
void startCarrier() {
  pinMode(3, OUTPUT);
  TCCR2A = 0;
  TCCR2B = 0;
  TCNT2  = 0;
  OCR2A  = 3;
  OCR2B  = 1;
  TCCR2A = _BV(COM2B1) | _BV(WGM21) | _BV(WGM20);
  TCCR2B = _BV(WGM22) | _BV(CS20);   // no prescaler
}

// ---------- Row selection ----------
// Write all 4 address bits with ONE instruction to the PORTD register (PD4..PD7),
// so there are no intermediate addresses (as with four digitalWrite calls of ~4 µs each).
// Bits PD0..PD3 (RX, TX, D2, D3) are preserved: mask 0x0F.
// ATOMIC_BLOCK — so an interrupt can't sneak in between reading and writing PORTD.
inline void selectRow(uint8_t r) {
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    PORTD = (PORTD & 0x0F) | ((r & 0x0F) << 4);
  }
}

void waitUs(uint16_t us) {
  if (us == 0) return;
  if (us > 16000) {               // delayMicroseconds is accurate only up to ~16 ms
    delay(us / 1000);
    delayMicroseconds(us % 1000);
  } else {
    delayMicroseconds(us);
  }
}

// ---------- Scanning ----------
uint16_t frameVals[NR * NC];

void scanFrame() {
  for (uint8_t r = 0; r < NR; r++) {
    selectRow(r);
    waitUs(settleUs);
    for (uint8_t c = 0; c < NC; c++) {
      uint8_t pin = COL_PINS[c];
      // Discard the first reading after switching the ADC channel:
      // the source impedance is 100 kΩ (recommended <= 10 kΩ), and the ADC
      // sample-and-hold capacitor still remembers the previous column.
      analogRead(pin);
      uint32_t sum = 0;
      for (uint8_t k = 0; k < avgCount; k++) sum += analogRead(pin);
      frameVals[r * NC + c] = (sum + avgCount / 2) / avgCount;   // rounding
    }
  }
}

void sendFrame(uint32_t t0) {
  Serial.print('F');
  Serial.print(',');
  Serial.print(t0);
  for (uint8_t i = 0; i < NR * NC; i++) {
    Serial.print(',');
    Serial.print(frameVals[i]);
  }
  Serial.print('\n');
}

void sendInfo() {
  Serial.print(F("I,"));
  Serial.print(NR);       Serial.print(',');
  Serial.print(NC);       Serial.print(',');
  Serial.print(avgCount); Serial.print(',');
  Serial.print(settleUs); Serial.print('\n');
}

// ---------- Commands ----------
char     pendingCmd = 0;     // 'a' or 'd' waiting for a number
uint32_t pendingNum = 0;
bool     haveDigits = false;

void finishPending() {
  if (pendingCmd && haveDigits) {
    if (pendingCmd == 'a') avgCount = constrain(pendingNum, 1UL, 64UL);
    if (pendingCmd == 'd') settleUs = constrain(pendingNum, 0UL, 10000UL);
    sendInfo();
  }
  pendingCmd = 0;
  pendingNum = 0;
  haveDigits = false;
}

void handleSerial() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch >= '0' && ch <= '9') {
      if (pendingCmd) {
        if (pendingNum < 100000UL) pendingNum = pendingNum * 10 + (ch - '0');
        haveDigits = true;
      }
      continue;
    }
    finishPending();                 // any non-digit character terminates the number
    if (ch >= 'A' && ch <= 'Z') ch += 'a' - 'A';
    switch (ch) {
      case 'a':
      case 'd':
        pendingCmd = ch;
        break;
      case 'p':
        paused = !paused;
        Serial.println(paused ? F("# paused") : F("# running"));
        break;
      case 'i':
        sendInfo();
        break;
      default:                       // '\n', '\r', spaces etc. — ignored
        break;
    }
  }
}

void setup() {
  Serial.begin(BAUD);
  DDRD |= 0xF0;                      // D4..D7 — outputs (address)
  selectRow(0);
  startCarrier();
  for (uint8_t c = 0; c < NC; c++) pinMode(COL_PINS[c], INPUT);
  Serial.println(F("# touch_matrix ready"));
  sendInfo();
}

void loop() {
  handleSerial();
  if (paused) return;
  uint32_t t0 = millis();
  scanFrame();
  sendFrame(t0);
}
