#pragma once
#include <cstdint>
#include <cstddef>
#include <string>
#include <sstream>
#include <iomanip>
#include <deque>
#include <cmath>
#include <vector>
#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define HEX 16
#define VARIANT_MCK 84000000UL
#define TC6_IRQn 33
#define ID_TC6 33
#define TC_SR_CPCS 16
#define TC_IER_CPCS 16
#define TC_IDR_CPCS 16
#define TC_CMR_TCCLKS_TIMER_CLOCK1 0
#define TC_CMR_WAVE 1
#define TC_CMR_WAVSEL_UP_RC 2
using std::isfinite;
struct Pio { uint32_t PIO_SODR=0, PIO_CODR=0; };
struct PinDescription { Pio *pPort; uint32_t ulPin; };
Pio ports[64];
PinDescription g_APinDescription[64];
struct TcChannel { uint32_t TC_IDR=0, TC_IER=0; };
struct Tc { TcChannel TC_CHANNEL[3]; } timer2;
Tc *TC2 = &timer2;
bool timerEnabled=false, irqEnabled=false;
uint32_t timerRc=0, fakeMillis=0;
std::deque<uint32_t> timerStatuses;
void NVIC_DisableIRQ(int) { irqEnabled=false; }
void NVIC_EnableIRQ(int) { irqEnabled=true; }
void NVIC_ClearPendingIRQ(int) {}
void NVIC_SetPriority(int,int) {}
void pmc_set_writeprotect(bool) {}
void pmc_enable_periph_clk(int) {}
void TC_Stop(Tc*,int) { timerEnabled=false; }
void TC_Start(Tc*,int) { timerEnabled=true; }
void TC_Configure(Tc*,int,int) { timerEnabled=false; }
void TC_SetRC(Tc*,int,uint32_t n) { timerRc=n; }
uint32_t TC_GetStatus(Tc*,int) {
  if(timerStatuses.empty()) return 0;
  auto v=timerStatuses.front(); timerStatuses.pop_front(); return v;
}
void digitalWrite(uint8_t,int) {}
void pinMode(uint8_t,int) {}
void delay(unsigned long) {}
void delayMicroseconds(unsigned long) {}
uint32_t millis() { return fakeMillis; }
class MockSerial {
public:
  std::string input, output;
  void begin(unsigned long) {}
  int available() { return static_cast<int>(input.size()); }
  char read() { char c=input[0]; input.erase(0,1); return c; }
  template<class T> void print(T v) { std::ostringstream s; s<<v; output+=s.str(); }
  void print(uint8_t v) { print(static_cast<unsigned>(v)); }
  void print(double v,int precision) { std::ostringstream s; s<<std::fixed<<std::setprecision(precision)<<v; output+=s.str(); }
  void print(uint32_t v,int base) { std::ostringstream s; if(base==16) s<<std::hex<<std::uppercase; s<<v; output+=s.str(); }
  template<class T> void println(T v) { print(v); output+="\r\n"; }
  void println() { output+="\r\n"; }
} Serial;
