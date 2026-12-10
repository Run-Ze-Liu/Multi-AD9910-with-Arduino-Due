#pragma once
#include <cstdint>
#include <vector>
#define MSBFIRST 1
#define SPI_MODE0 0
struct SPISettings { SPISettings(uint32_t,int,int) {} };
struct MockSPI {
  std::vector<uint8_t> bytes;
  bool transaction=false;
  void begin() {}
  void beginTransaction(const SPISettings&) { transaction=true; }
  void endTransaction() { transaction=false; }
  uint8_t transfer(uint8_t v) { bytes.push_back(v); return 0; }
} SPI;
