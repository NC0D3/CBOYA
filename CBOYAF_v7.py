# CBOYAF - Fusion basada en CBOYA1; vista previa adaptada de CBOYA2.
import glob
import os
import pwd
import csv
import time
import threading
from functools import wraps
import sys
import subprocess
from PyQt5.QtCore import Qt,QTimer,QSize,QThread,pyqtSignal
from PyQt5.QtGui import QPixmap, QColor, QFontDatabase, QFont, QIcon, QImage, QPainter, QPainterPath
from PyQt5.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QPushButton, QLabel, QGraphicsDropShadowEffect, QSizePolicy, QFrame, QStackedWidget, QScrollArea, QLineEdit, QTableWidget, QTableWidgetItem, QMessageBox, QSlider, QComboBox

#variables
main_color="#005281"
# Ruta relativa a la carpeta desde donde se ejecuta CBOYA
LOGO_CBOYA = "media/LOGO.png"
SPLASH_MIN_MS = 1200
dark_color="#113042"
light_color="#E1DEE3"
asparagus_color="#679436"

if __name__ == "__main__":
    app = QApplication(sys.argv)
    splash = QWidget()
    splash.setStyleSheet("background:#005281;color:white;")
    splash.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
    ly = QVBoxLayout(splash)
    ly.setContentsMargins(40,40,40,40)
    ly.addStretch()
    logo = QLabel()
    logo.setAlignment(Qt.AlignCenter)
    pix = QPixmap(LOGO_CBOYA)
    if not pix.isNull():
        logo.setPixmap(pix.scaled(150,150,Qt.KeepAspectRatio,Qt.SmoothTransformation))
        ly.addWidget(logo)
    titulo = QLabel("CBOYA")
    titulo.setAlignment(Qt.AlignCenter)
    titulo.setFont(QFont("Arial",48,QFont.Bold))
    ly.addWidget(titulo)
    estado = QLabel("Iniciando sistema...\\nPor favor, espere.")
    estado.setAlignment(Qt.AlignCenter)
    estado.setFont(QFont("Arial",22))
    ly.addWidget(estado)
    ly.addStretch()
    splash.showFullScreen()
    splash.raise_()
    app.processEvents()

import serial
from PIL import Image, ImageTk
import matplotlib.pyplot as plt
import cv2
from skimage import morphology
from libcamera import controls
from gpiozero import PWMLED,Button
import rooter
from picamera2 import Picamera2
import numpy as np

# CBOYAF: vista previa separada, sin compartir capturas simultaneas.
class LiveViewWorker(QThread):
    frame_ready = pyqtSignal(QImage, QImage)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.enabled = threading.Event()
        self.stopping = threading.Event()
        self.capture_lock = threading.Lock()

    def run(self):
        while not self.stopping.is_set():
            if not self.enabled.wait(0.1):
                continue
            try:
                with self.capture_lock:
                    if not self.enabled.is_set() or self.stopping.is_set():
                        continue
                    camera = self.window.picam
                    if camera is None:
                        continue
                    frame = camera.capture_array()
                    threshold = self.window.threshold
                if frame is None or frame.ndim != 3:
                    continue
                # Mantener la conversion de color de CBOYA1.
                gray = np.asarray(Image.fromarray(frame).convert('L'))
                binary = np.where(gray > threshold, 255, 0).astype(np.uint8)
                rgb = np.ascontiguousarray(frame[..., ::-1])
                h, w = rgb.shape[:2]
                original = QImage(rgb.data, w, h, rgb.strides[0], QImage.Format_RGB888).copy()
                bw = QImage(binary.data, w, h, binary.strides[0], QImage.Format_Grayscale8).copy()
                if self.enabled.is_set():
                    self.frame_ready.emit(original, bw)
            except Exception as exc:
                if self.enabled.is_set():
                    print(f'Error LiveView: {exc}')
                self.stopping.wait(0.1)
            self.stopping.wait(0.03)

    def pause(self):
        self.enabled.clear()
        # Esperar a que la captura anterior termine antes de usar la camara.
        acquired = self.capture_lock.acquire(timeout=5)
        if acquired:
            self.capture_lock.release()
        return acquired

    def shutdown(self):
        self.enabled.clear()
        self.stopping.set()
        return self.wait(5000)


def exclusive_camera(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        outer = self._camera_exclusive == 0
        self._camera_exclusive += 1
        try:
            if self._cerrando:
                return None
            if outer and not self.liveview_worker.pause():
                print('No se pudo liberar la camara para ' + method.__name__)
                return None
            return method(self, *args, **kwargs)
        except CierreSolicitado:
            return None
        finally:
            self._camera_exclusive -= 1
            if outer and self._cerrando:
                QTimer.singleShot(0, self.close)
            elif outer and self._preview_requested and self.picam is not None:
                self.liveview_worker.enabled.set()
    return wrapped


class CierreSolicitado(Exception):
    pass


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.brightness=50
        self.threshold=127
        self.picam=None
        self.ser=None
        self._camera_exclusive=0
        self._preview_requested=False
        self.emerFlag=False
        self._cerrando=False
        self._cierre_en_curso=False
        self._apagar_raspberry=False
        self._permitir_salida=False
        self._pantalla_apagado=None
        self.emergencia=Button(3,bounce_time=0.1)
        self.emergencia.when_pressed=self.terminar
        self.emergencia.when_released=self.desterminar
        # Configuración de la ventana principal
        self.setWindowTitle("CBOYA")
        self.setGeometry(0, 0, 1024, 600)
        self.showFullScreen()
        #carga del archivo setup
        if os.path.exists("setup.csv"):
            with open("setup.csv","r") as file:
                reader=csv.reader(file)
                data=list(reader)
                if len(data)>=2:
                    self.brightness=int(data[0][0]) if data[0] else 50
                    self.threshold=int(data[1][0]) if data[1] else 127
        else:
            print("no existe setup")
            with open("setup.csv","w",newline="") as file:
                writer=csv.writer(file)
                writer.writerow([50])
                writer.writerow([127])
            self.brightness=50
            self.threshold=127
        #configuracion pwm
        self.led=PWMLED(17)
        self.led.value=self.brightness/100.0
        #cargo la fuente
        font_db=QFontDatabase()
        font_id=font_db.addApplicationFont("media/Itim-Regular.ttf")
        familias=font_db.applicationFontFamilies(font_id)
        self.font_family=familias[0] if familias else "Sans Serif"
        font_family=self.font_family
        font=QFont(font_family)
        # Crear layout principal
        PrincipalLYT = QVBoxLayout()
        PrincipalLYT.setContentsMargins(0,0,0,0)
        PrincipalLYT.setSpacing(0)
        # Sección superior
        Menu= QWidget(self)
        Menu.setFixedHeight(120)
        Menu.setFixedWidth(1024)
        Menu.setStyleSheet(f"""
            background:qlineargradient(spread:pad,x1:0,y1:0,x2:0,y2:1,stop:0 {light_color},stop:0.5 {light_color},stop:0.51 {main_color},stop:1 {main_color})""")
        MenuLYT = QHBoxLayout(Menu)
        MenuLYT.setSpacing(0)
        MenuLYT.setContentsMargins(0,0,0,0)
        # logo y etiqueta
        self.MenuBTNS=[]
        Nombre= QFrame(self)
        Nombre.setFixedHeight(120)
        Nombre.setFixedWidth(256)
        Nombre.setStyleSheet(f"background-color:{light_color}; border-bottom-right-radius: 40px;")
        NombreLYT=QHBoxLayout(Nombre)
        self.MenuBTNS.append(Nombre)
        # Logo
        LogoLBL = QLabel(self)
        pixmap = QPixmap(LOGO_CBOYA)
        LogoLBL.setPixmap(pixmap)
        LogoLBL.setScaledContents(True)
        LogoLBL.setFixedHeight(110)
        LogoLBL.setFixedWidth(79)
        # texto
        CboyaLBL=QLabel("C-BOYA",self)
        CboyaLBL.setFont(font)
        CboyaLBL.setStyleSheet(f"color:{main_color}; font-size: 42px;")
        #se agrega logo y texto a nombre
        NombreLYT.addWidget(LogoLBL)
        NombreLYT.addWidget(CboyaLBL)
        #se agrega el nombre al menu
        MenuLYT.addWidget(Nombre)
        # Botones
        DiagnosticoBTN=QPushButton("        Modo\n  Diagnóstico", self)
        DiagnosticoBTN.setIcon(self.create_colored_icon("media/DiagnosticoICON.png",QColor(light_color)))
        DiagnosticoBTN.setIconSize(QSize(87,87))
        DiagnosticoBTN.setStyleSheet(f"outline:none;color: {light_color};background-color:{main_color}; border-top-right-radius: 40px;border-top-left-radius: 40px;")
        DiagnosticoBTN.setFont(QFont(font_family,18))
        DiagnosticoBTN.setFixedHeight(120)
        DiagnosticoBTN.setFixedWidth(256)
        MenuLYT.addWidget(DiagnosticoBTN)
        self.MenuBTNS.append(DiagnosticoBTN)
        
        MedicionBTN=QPushButton("        Modo\n     Medición", self)
        MedicionBTN.setIcon(self.create_colored_icon("media/MedicionICON.png",QColor(main_color)))
        MedicionBTN.setIconSize(QSize(87,87))
        MedicionBTN.setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color}; border-top-right-radius: 40px;border-top-left-radius: 40px; border-bottom-left-radius: 40px; border: 3px solid {main_color};")
        MedicionBTN.setFont(QFont(font_family,18))
        MedicionBTN.setFixedHeight(120)
        MedicionBTN.setFixedWidth(256)
        MenuLYT.addWidget(MedicionBTN)
        self.MenuBTNS.append(MedicionBTN)
        
        CalibracionBTN=QPushButton("Modo\nCalibración", self)
        CalibracionBTN.setIcon(self.create_colored_icon("media/CalibracionICON.png",QColor(main_color)))
        CalibracionBTN.setIconSize(QSize(65,65))
        CalibracionBTN.setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color}; border-top-right-radius: 40px;border-top-left-radius: 40px; border: 3px solid {main_color};")
        CalibracionBTN.setFont(QFont(font_family,15))
        CalibracionBTN.setFixedHeight(120)
        CalibracionBTN.setFixedWidth(192)
        MenuLYT.addWidget(CalibracionBTN)
        self.MenuBTNS.append(CalibracionBTN)

        self.CerrarBTN=QPushButton("⏻", self)
        self.CerrarBTN.setToolTip("Cerrar CBOYA y apagar la Raspberry Pi")
        self.CerrarBTN.setAccessibleName("Cerrar y apagar")
        self.CerrarBTN.setFont(QFont("DejaVu Sans", 30))
        self.CerrarBTN.setFixedSize(64,120)
        self.CerrarBTN.setStyleSheet(f"""
            QPushButton {{color:{light_color};background-color:#A52A2A;border:0;
                border-top-left-radius:18px;}}
            QPushButton:pressed {{background-color:#721C1C;}}
            QPushButton:disabled {{background-color:#777777;}}
        """)
        MenuLYT.addWidget(self.CerrarBTN)
        self.CerrarBTN.clicked.connect(lambda _checked=False: self.solicitar_apagado())
        
        DiagnosticoBTN.clicked.connect(lambda _,b=DiagnosticoBTN: self.modo_diagnostico(b))
        MedicionBTN.clicked.connect(lambda _,b=MedicionBTN: self.modo_medicion(b))
        CalibracionBTN.clicked.connect(lambda _,b=CalibracionBTN: self.modo_calibracion(b))
        PrincipalLYT.addWidget(Menu)
        
        # Sección inferior
        self.Cuerpo=QStackedWidget(self)
        self.Cuerpo.setStyleSheet(f"background-color:{main_color}")
        
        #Cuerpo Diagnostico
        Diagnostico=QWidget(self)
        DiagnosticoLYT=QHBoxLayout(Diagnostico)
        #texto de notificacion
        self.DiagnosticoLBL=QLabel("",Diagnostico)
        self.DiagnosticoLBL.setStyleSheet(f"color:{light_color};")
        self.DiagnosticoLBL.setAlignment(Qt.AlignTop)
        self.DiagnosticoLBL.setFont(QFont(font_family,15))
        self.DiagnosticoLBL.setWordWrap(True)
        scroll=QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(f"""
            QScrollArea{{
                outline:none;
                border:none;
            }}
            
            QScrollBar:vertical{{
                outline:none;
                border:none;
                width:20px;
            }}
            QScrollBar::handle:vertical{{
                background:{dark_color};
                border-radius:10px;
                outline:none;
                border:none;
            }}
            
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{{
                height:0px;
            }}
        
        """)
        scroll.setWidget(self.DiagnosticoLBL)
        #boton de inicio
        DiagnosticoInicioBTN=QPushButton("    INICIAR", self)
        DiagnosticoInicioBTN.setIcon(self.create_colored_icon("media/PlayICON.png",QColor(light_color)))
        DiagnosticoInicioBTN.setIconSize(QSize(84,84))
        DiagnosticoInicioBTN.setStyleSheet(f"margin:10px;outline:none;color:{light_color};background-color:{asparagus_color};border-radius:40px;")
        DiagnosticoInicioBTN.setFont(QFont(font_family,33))
        DiagnosticoInicioBTN.setFixedHeight(200)
        DiagnosticoInicioBTN.setFixedWidth(400)
        #adicion al layout
        DiagnosticoLYT.addWidget(scroll)
        DiagnosticoLYT.addWidget(DiagnosticoInicioBTN)
        DiagnosticoInicioBTN.clicked.connect(lambda _,b=DiagnosticoInicioBTN: self.diagnosticar())
        self.Cuerpo.addWidget(Diagnostico)
        
        #######Cuerpo Medicion
        Medicion=QWidget(self)
        MedicionLYT=QHBoxLayout(Medicion)
        #lado izquierdo de medicion
        MedicionLeft=QWidget(self)
        MedicionLeftLYT=QVBoxLayout(MedicionLeft)
        #ingreso de datos
        MedicionIN=QWidget(self)
        MedicionINLYT=QHBoxLayout(MedicionIN)
        #lote
        label=QLabel("LOTE:",self)
        label.setStyleSheet(f"color:{light_color}")
        label.setFont(QFont(font_family,18))
        MedicionINLYT.addWidget(label)
        self.LoteIN=QPushButton("", self)
        self.LoteIN.setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color};border-radius:10px;")
        self.LoteIN.setFont(QFont(font_family,18))
        self.LoteIN.setFixedHeight(30)
        self.LoteIN.setFixedWidth(200)
        self.LoteIN.clicked.connect(lambda: self.Cuerpo.setCurrentIndex(3))
        MedicionINLYT.addWidget(self.LoteIN)
        #replicas
        label=QLabel("REP:",self)
        label.setStyleSheet(f"color:{light_color}")
        label.setFont(QFont(font_family,18))
        MedicionINLYT.addWidget(label)
        self.ReplicaIN=QPushButton("1", self)
        self.ReplicaIN.setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color};border-radius:10px;")
        self.ReplicaIN.setFont(QFont(font_family,18))
        self.ReplicaIN.setFixedHeight(30)
        self.ReplicaIN.setFixedWidth(80)
        self.ReplicaIN.clicked.connect(lambda: self.Cuerpo.setCurrentIndex(4))
        MedicionINLYT.addWidget(self.ReplicaIN)
        #fecha
        label=QLabel("FECHA:",self)
        label.setStyleSheet(f"color:{light_color}")
        label.setFont(QFont(font_family,18))
        MedicionINLYT.addWidget(label)
        self.FechaIN=QPushButton("", self)
        self.FechaIN.setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color};border-radius:10px;")
        self.FechaIN.setFont(QFont(font_family,18))
        self.FechaIN.setFixedHeight(30)
        self.FechaIN.setFixedWidth(150)
        self.FechaIN.clicked.connect(lambda: self.Cuerpo.setCurrentIndex(5))
        MedicionINLYT.addWidget(self.FechaIN)
        MedicionLeftLYT.addWidget(MedicionIN)
        #tabla de registro
        self.MedicionTBL=QTableWidget(self)
        self.MedicionTBL.setColumnCount(5)
        self.MedicionTBL.setHorizontalHeaderLabels(["LOTE","PROM.","MAX.1","MAX.2","FECHA"])
        self.MedicionTBL.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding)
        self.MedicionTBL.setFont(QFont(font_family,13))
        self.MedicionTBL.horizontalHeader().setFont(QFont(font_family,13))
        self.MedicionTBL.horizontalHeader().setSectionResizeMode(0,self.MedicionTBL.horizontalHeader().Stretch)
        self.MedicionTBL.setColumnWidth(1,120)
        self.MedicionTBL.setColumnWidth(2,120)
        self.MedicionTBL.setColumnWidth(3,120)
        self.MedicionTBL.setColumnWidth(4,120)
        self.MedicionTBL.verticalHeader().setVisible(False)
        self.MedicionTBL.setEditTriggers(QTableWidget.NoEditTriggers)
        self.MedicionTBL.setStyleSheet(f"""
            QHeaderView::section{{
                outline:none;
                background-color:{dark_color};
                color:white;
                border: 2px solid {light_color};
            }}
            
            QHeaderView::section:first{{
                border-top-left-radius:15px;
                border-bottom-left-radius:15px;
            }}
            
            QHeaderView::section:last{{
                border-top-right-radius:15px;
                border-bottom-right-radius:15px;
            }}
            
            QTableWidget::item{{
                color:{light_color};
                
            }}
            QTableWidget{{
                outline:none;
                gridline-color:{light_color};
            }}
        """)
        
        TableScroll=QScrollArea(self)
        TableScroll.setWidgetResizable(True)
        TableScroll.setStyleSheet(f"""
            QScrollArea{{
                outline:none;
                border:none;
            }}
            
            QScrollBar:vertical{{
                outline:none;
                border:none;
                width:20px;
            }}
            QScrollBar::handle:vertical{{
                background:{dark_color};
                border-radius:10px;
                outline:none;
                border:none;
            }}
            
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{{
                height:0px;
            }}
        
        """)
        TableScroll.setWidget(self.MedicionTBL)
        MedicionLeftLYT.addWidget(TableScroll)
        ExportarBTN=QPushButton("EXPORTAR  CSV",self)
        ExportarBTN.setFont(QFont(font_family,18))
        ExportarBTN.setMinimumHeight(65)
        ExportarBTN.setCursor(Qt.PointingHandCursor)
        ExportarBTN.setStyleSheet(f"""
            QPushButton {{background:{asparagus_color};color:white;border:0;border-radius:20px;padding:10px;}}
            QPushButton:pressed {{background:{dark_color};}}
        """)
        ExportarBTN.clicked.connect(self.modo_exportar)
        MedicionLeftLYT.addWidget(ExportarBTN)
        
        #lado derecho
        MedicionRight=QWidget(self)
        MedicionRightLYT=QVBoxLayout(MedicionRight)
        self.CameraMedLBL=QLabel(Medicion)
        self.CameraMedLBL.setAlignment(Qt.AlignCenter)
        MedicionInicioBTN=QPushButton("  INICIAR", self)
        MedicionInicioBTN.setIcon(self.create_colored_icon("media/PlayICON.png",QColor(light_color)))
        MedicionInicioBTN.setIconSize(QSize(84,84))
        MedicionInicioBTN.setStyleSheet(f"outline:none;color:{light_color};background-color:{asparagus_color};border-radius:40px;")
        MedicionInicioBTN.setFont(QFont(font_family,33))
        MedicionInicioBTN.setFixedHeight(170)
        MedicionInicioBTN.setFixedWidth(60*5)
        MedicionInicioBTN.clicked.connect(lambda _checked=False: self.medir())
        MedicionRightLYT.addWidget(self.CameraMedLBL)
        MedicionRightLYT.addWidget(MedicionInicioBTN)
        
        MedicionLYT.addWidget(MedicionLeft)
        MedicionLYT.addWidget(MedicionRight)
        MedicionLYT.setStretch(0,1)
        MedicionLYT.setStretch(1,0)
        
        
        self.Cuerpo.addWidget(Medicion)
        
        #Cuerpo Calibracion
        Calibracion=QWidget(self)
        CalibracionLYT=QHBoxLayout(Calibracion)
        #cuerpo calibracion izquierdo
        CaliIzquierda=QWidget(self) 
        CaliIzquierdaLYT=QVBoxLayout(CaliIzquierda)
        self.CameraCaliLBL=QLabel(CaliIzquierda)
        self.CameraCaliLBL.setAlignment(Qt.AlignCenter)
        CaliIzquierdaLYT.addWidget(self.CameraCaliLBL)
        
        self.CameraCali2LBL=QLabel(CaliIzquierda)
        self.CameraCali2LBL.setAlignment(Qt.AlignCenter)
        CaliIzquierdaLYT.addWidget(self.CameraCali2LBL)
        
        CalibracionLYT.addWidget(CaliIzquierda)
        #cuerpo calibracion derecha
        CaliDerecha=QWidget(self) 
        CaliDerechaLYT=QVBoxLayout(CaliDerecha)
        label=QLabel("iluminacion",self)
        label.setFont(QFont(font_family,25))
        label.setFixedHeight(25)
        label.setStyleSheet(f"color:{light_color}")
        CaliDerechaLYT.addWidget(label)
        self.LuzSLDR=QSlider(Qt.Horizontal)
        self.LuzSLDR.setMinimum(1)
        self.LuzSLDR.setMaximum(50)
        self.LuzSLDR.setValue(self.brightness)
        self.LuzSLDR.setTickPosition(QSlider.TicksBelow)
        self.LuzSLDR.setTickInterval(5)
        self.LuzSLDR.setFixedHeight(50)
        self.LuzSLDR.setStyleSheet(f"""
            QSlider::groove:horizontal{{
                height: 10px;
                background:{light_color};
                border-radius: 5px;
            }}
            QSlider::handle:horizontal{{
                background:{dark_color};
                width:50px;
                height: 50px;
                border-radius:25px;
                margin: -20px 0;
            }}
            QSlider::sub-page:horizontal{{
                border-radius: 5px;
                background:{dark_color}
            }}
        """)
        self.LuzSLDR.valueChanged.connect(lambda value: setattr(self.led,'value',value/100.0))
        CaliDerechaLYT.addWidget(self.LuzSLDR)
        label=QLabel("umbral",self)
        label.setFont(QFont(font_family,25))
        label.setFixedHeight(25)
        label.setStyleSheet(f"color:{light_color}")
        CaliDerechaLYT.addWidget(label)
        self.UmbralSLDR=QSlider(Qt.Horizontal,self)
        self.UmbralSLDR.setRange(0,255)
        self.UmbralSLDR.setValue(self.threshold)
        self.UmbralSLDR.setFixedHeight(60)
        self.UmbralSLDR.setStyleSheet(f"""
            QSlider::groove:horizontal{{
                height: 10px;
                background:{light_color};
                border-radius: 5px;
            }}
            QSlider::handle:horizontal{{
                background:{dark_color};
                width:50px;
                height: 50px;
                border-radius:25px;
                margin: -20px 0;
            }}
            QSlider::sub-page:horizontal{{
                border-radius: 5px;
                background:{dark_color}
            }}
        """)
        self.UmbralSLDR.valueChanged.connect(lambda value: setattr(self, 'threshold', value))
        CaliDerechaLYT.addWidget(self.UmbralSLDR)
        CaliSaveBTN=QPushButton("GUARDAR", self)
        CaliSaveBTN.setStyleSheet(f"background:{light_color};color:{main_color};border-radius:30px")
        CaliSaveBTN.setFixedHeight(80)
        CaliSaveBTN.setFont(QFont(font_family,20))
        CaliSaveBTN.clicked.connect(lambda _checked=False: self.save_config())
        CaliDerechaLYT.addWidget(CaliSaveBTN)
        CalibracionLYT.addWidget(CaliDerecha)
        self.Cuerpo.addWidget(Calibracion)
        
        #########teclado alfanumerico
        TecladoAlfa=QWidget(self)
        TecladoAlfaLYT=QGridLayout(TecladoAlfa)
        Keys=[
            ['Label','Cancelar','Aceptar'],
            ['1','2','3','4','5','6','7','8','9','0'],
            ['Q','W','E','R','T','Y','U','I','O','P'],
            ['A','S','D','F','G','H','J','K','L','Ñ'],
            ['Z','X','C','V','B','N','M','Borrar']
        ]
        
        for row,key_row in enumerate(Keys):
            for col,key in enumerate(key_row):
                if key == "Label":
                    LabelTecladoAlfa = QLabel("",self)
                    LabelTecladoAlfa.setStyleSheet(f"outline:none;color:{light_color};")
                    LabelTecladoAlfa.setFont(QFont(font_family,33))
                    TecladoAlfaLYT.addWidget(LabelTecladoAlfa,row,col,1,6)
                elif key == "Cancelar":
                    Cancelar = QPushButton(key,self)
                    Cancelar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Cancelar.setFont(QFont(font_family,24))
                    Cancelar.setFixedHeight(Cancelar.height()*2)
                    TecladoAlfaLYT.addWidget(Cancelar,row,6,1,2)
                    Cancelar.clicked.connect(lambda:(self.Cuerpo.setCurrentIndex(1),LabelTecladoAlfa.setText("")))
                elif key == "Aceptar":
                    Aceptar = QPushButton(key,self)
                    Aceptar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Aceptar.setFont(QFont(font_family,24))
                    Aceptar.setFixedHeight(Aceptar.height()*2)
                    TecladoAlfaLYT.addWidget(Aceptar,row,8,1,2)
                    Aceptar.clicked.connect(lambda:(self.LoteIN.setText(LabelTecladoAlfa.text()),LabelTecladoAlfa.setText(""),self.Cuerpo.setCurrentIndex(1)))
                elif key == "Borrar":
                    Borrar = QPushButton(key,self)
                    Borrar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Borrar.setFont(QFont(font_family,24))
                    Borrar.setFixedHeight(Borrar.height()*2)
                    TecladoAlfaLYT.addWidget(Borrar,row,col,1,3)
                    Borrar.clicked.connect(lambda _,lbl=LabelTecladoAlfa:lbl.setText(lbl.text()[:-1]))
                else:
                    Tecla = QPushButton(key,self)
                    Tecla.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Tecla.setFont(QFont(font_family,24))
                    Tecla.setFixedHeight(Tecla.height()*2)
                    TecladoAlfaLYT.addWidget(Tecla,row,col,1,1)
                    Tecla.clicked.connect(lambda _,k=key,lbl=LabelTecladoAlfa:lbl.setText((lbl.text()+k)[:10]))
        self.Cuerpo.addWidget(TecladoAlfa)        
        
        #########teclado replicas
        TecladoNum1=QWidget(self)
        TecladoNum1LYT=QGridLayout(TecladoNum1)
        Keys=[
            ['Label','Cancelar','Aceptar'],
            ['1','2','3'],
            ['4','5','6'],
            ['Borrar']
        ]
        
        for row,key_row in enumerate(Keys):
            for col,key in enumerate(key_row):
                if key == "Label":
                    LabelTecladoNum1 = QLabel("",self)
                    LabelTecladoNum1.setStyleSheet(f"outline:none;color:{light_color};")
                    LabelTecladoNum1.setFont(QFont(font_family,33))
                    TecladoNum1LYT.addWidget(LabelTecladoNum1,row,col,1,1)
                elif key == "Cancelar":
                    Cancelar = QPushButton(key,self)
                    Cancelar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Cancelar.setFont(QFont(font_family,24))
                    Cancelar.setFixedHeight(Cancelar.height()*2)
                    TecladoNum1LYT.addWidget(Cancelar,row,col,1,1)
                    Cancelar.clicked.connect(lambda:(self.Cuerpo.setCurrentIndex(1),LabelTecladoNum1.setText("")))
                elif key == "Aceptar":
                    Aceptar = QPushButton(key,self)
                    Aceptar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Aceptar.setFont(QFont(font_family,24))
                    Aceptar.setFixedHeight(Aceptar.height()*2)
                    TecladoNum1LYT.addWidget(Aceptar,row,col,1,1)
                    Aceptar.clicked.connect(lambda:(self.ReplicaIN.setText(LabelTecladoNum1.text()),LabelTecladoNum1.setText(""),self.Cuerpo.setCurrentIndex(1)))
                elif key == "Borrar":
                    Borrar = QPushButton(key,self)
                    Borrar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Borrar.setFont(QFont(font_family,24))
                    Borrar.setFixedHeight(Borrar.height()*2)
                    TecladoNum1LYT.addWidget(Borrar,row,col,1,1)
                    Borrar.clicked.connect(lambda _,lbl=LabelTecladoNum1:lbl.setText(lbl.text()[:-1]))
                else:
                    Tecla = QPushButton(key,self)
                    Tecla.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Tecla.setFont(QFont(font_family,24))
                    Tecla.setFixedHeight(Tecla.height()*2)
                    TecladoNum1LYT.addWidget(Tecla,row,col,1,1)
                    Tecla.clicked.connect(lambda _,k=key,lbl=LabelTecladoNum1:lbl.setText((lbl.text()+k)[:1]))
        self.Cuerpo.addWidget(TecladoNum1)        
        
        #########teclado fecha
        TecladoDate=QWidget(self)
        TecladoDateLYT=QGridLayout(TecladoDate)
        Keys=[
            ['Label','Cancelar','Aceptar'],
            ['1','2','3'],
            ['4','5','6'],
            ['7','8','9'],
            ['/','0','Borrar']
        ]
        
        for row,key_row in enumerate(Keys):
            for col,key in enumerate(key_row):
                if key == "Label":
                    LabelTecladoDate = QLabel("",self)
                    LabelTecladoDate.setStyleSheet(f"outline:none;color:{light_color};")
                    LabelTecladoDate.setFont(QFont(font_family,33))
                    TecladoDateLYT.addWidget(LabelTecladoDate,row,col,1,1)
                elif key == "Cancelar":
                    Cancelar = QPushButton(key,self)
                    Cancelar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Cancelar.setFont(QFont(font_family,24))
                    Cancelar.setFixedHeight(Cancelar.height()*2)
                    TecladoDateLYT.addWidget(Cancelar,row,col,1,1)
                    Cancelar.clicked.connect(lambda:(self.Cuerpo.setCurrentIndex(1),LabelTecladoDate.setText("")))
                elif key == "Aceptar":
                    Aceptar = QPushButton(key,self)
                    Aceptar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Aceptar.setFont(QFont(font_family,24))
                    Aceptar.setFixedHeight(Aceptar.height()*2)
                    TecladoDateLYT.addWidget(Aceptar,row,col,1,1)
                    Aceptar.clicked.connect(lambda:(self.FechaIN.setText(LabelTecladoDate.text()),LabelTecladoDate.setText(""),self.Cuerpo.setCurrentIndex(1)))
                elif key == "Borrar":
                    Borrar = QPushButton(key,self)
                    Borrar.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Borrar.setFont(QFont(font_family,24))
                    Borrar.setFixedHeight(Borrar.height()*2)
                    TecladoDateLYT.addWidget(Borrar,row,col,1,1)
                    Borrar.clicked.connect(lambda _,lbl=LabelTecladoDate:lbl.setText(lbl.text()[:-1]))
                else:
                    Tecla = QPushButton(key,self)
                    Tecla.setStyleSheet(f"outline:none;background-color:{light_color};color:{main_color};border-radius:20px;")
                    Tecla.setFont(QFont(font_family,24))
                    Tecla.setFixedHeight(Tecla.height()*2)
                    TecladoDateLYT.addWidget(Tecla,row,col,1,1)
                    Tecla.clicked.connect(lambda _,k=key,lbl=LabelTecladoDate:lbl.setText((lbl.text()+k)[:10]))
        self.Cuerpo.addWidget(TecladoDate)        
        
        ########selector de usb
        self.USB=QWidget(self)
        self.USBLYT=QVBoxLayout(self.USB)
        self.Cuerpo.addWidget(self.USB)
        
        
        PrincipalLYT.addWidget(self.Cuerpo)
        # Asignar el layout principal
        self.setLayout(PrincipalLYT)
        #temporizador
        self.timer=QTimer()
        self.liveview_worker=LiveViewWorker(self)
        self.liveview_worker.frame_ready.connect(self.LiveView)
        self.liveview_worker.start()
        self.stop_preview()
        
        QTimer.singleShot(1000,self.diagnosticar)
        
    @exclusive_camera
    def medir(self):
        self.start_preview()
        send="medicion\n"
        self.ser.write(send.encode())
        send=self.ReplicaIN.text()+"\n"
        self.ser.write(send.encode())
        respuesta=""
        while True:
            self._procesar_eventos()
            if self.emerFlag==True:
                print("emergencia!!!")
                send="exit\n"
                self.ser.write(send.encode())
                send="exit\n"
                self.ser.write(send.encode())
                send="exitM\n"                    
                self.ser.write(send.encode())
                return None
            if self.ser.in_waiting>0:
                respuesta = self.ser.readline().decode().strip()
                break
        print(f"{respuesta}")
        if respuesta=="rM":
            for i in range(1,1+int(self.ReplicaIN.text())):
                send="sigM\n"
                self.ser.write(send.encode())
                Pmedible=np.empty(0)
                #label:comprobar
                correct=0
                while correct==0:
                    respuesta=""
                    while True:
                        self._procesar_eventos()
                        if self.emerFlag==True:
                            print("emergencia!!!")
                            send="exit\n"
                            self.ser.write(send.encode())
                            send="exit\n"
                            self.ser.write(send.encode())
                            send="exitM\n"                    
                            self.ser.write(send.encode())
                            return None
                        if self.ser.in_waiting>0:
                            respuesta = self.ser.readline().decode().strip()
                            break
                    print(f"{respuesta}")
                    if respuesta=="rm":
                        #comprobar cebolla
                        frame=self.picam.capture_array()
                        img = Image.fromarray(frame).convert('L')
                        width, height = img.size
                        binarized = np.array(img.point(lambda p: 1 if p > self.threshold else 0, mode='1')).astype(np.uint8)
                        smoothed = cv2.GaussianBlur(binarized, (5, 5), 0)
                        if np.sum(np.sum(smoothed, axis=1))==0:
                            send="dcebolla\n"
                            self.ser.write(send.encode())
                            respuesta=""
                            while True:
                                self._procesar_eventos()
                                if self.emerFlag==True:
                                    print("emergencia!!!")
                                    send="exit\n"
                                    self.ser.write(send.encode())
                                    send="exit\n"
                                    self.ser.write(send.encode())
                                    send="exitM\n"                    
                                    self.ser.write(send.encode())
                                    return None
                                if self.ser.in_waiting>0:
                                    respuesta = self.ser.readline().decode().strip()
                                    break
                            print(f"{respuesta}")
                            if respuesta=="scebolla":
                                send="again\n"
                                self.ser.write(send.encode())
                                correct=0
                            if respuesta=="ncebolla":
                                send="exit\n"                    
                                self.ser.write(send.encode())
                                QMessageBox.critical(self,"Error","No hay cebolla o esta mal calibrado")
                                distancias=None
                                return None
                        else:
                            correct=1
                    send="r\n"                    
                    self.ser.write(send.encode())
                for j in range(1,7):
                    print(f"foto {j} de muestra {i}")
                    respuesta=""
                    send="next\n"
                    self.ser.write(send.encode())
                    while True:
                        self._procesar_eventos()
                        if self.emerFlag==True:
                            print("emergencia!!!")
                            send="exit\n"
                            self.ser.write(send.encode())
                            send="exit\n"
                            self.ser.write(send.encode())
                            send="exitM\n"                    
                            self.ser.write(send.encode())
                            return None
                        if self.ser.in_waiting>0:
                            respuesta = self.ser.readline().decode().strip()
                            break
                    print(f"{respuesta}")
                    if respuesta=="r":
                        try:
                            self._espera_cierre(0.1)
                            frame=self.picam.capture_array()
                            distancias=rooter.rooteador(frame,self.threshold)
                            self._procesar_eventos()
                            if self.emerFlag==True:
                                print("emergencia!!!")
                                send="exit\n"
                                self.ser.write(send.encode())
                                send="exit\n"
                                self.ser.write(send.encode())
                                send="exitM\n"                    
                                self.ser.write(send.encode())
                                return None
                            if distancias is not None: 
                                Pmedible=np.append(Pmedible,distancias)
                        except Exception as e:
                            print(e)
                            QMessageBox.critical(self,"Error","No hay cebolla o esta mal calibrado")
                            distancias=None
                            send="exit\n"                    
                            self.ser.write(send.encode())
                            return None
                        if distancias is not None:
                            print(f"Numero total de distancias calculadas: {len(distancias)}")
                            for k, distancia in enumerate(distancias):
                                print(f"Distancia {k+1}: {distancia:.3f} mm")
                Pmedible=np.sort(Pmedible)
                vren=np.round(Pmedible)
                vuni=np.unique(vren)
                DF=np.array([])
                for valor in vuni:
                    grp=Pmedible[vren==valor]
                    prom=np.mean(grp)
                    DF=np.append(DF,prom)
                print(f"distancias juntas: {DF}")
                DFP=np.mean(DF)
                try:                    
                    self.MedicionTBL.insertRow(self.MedicionTBL.rowCount())
                    Lote=QTableWidgetItem(self.LoteIN.text()+f".{i}")
                    Lote.setTextAlignment(Qt.AlignCenter)
                    self.MedicionTBL.setItem(self.MedicionTBL.rowCount()-1,0,Lote)
                    Prom=QTableWidgetItem(f"{DFP:.3f}")
                    Prom.setTextAlignment(Qt.AlignCenter)
                    self.MedicionTBL.setItem(self.MedicionTBL.rowCount()-1,1,Prom)
                    max1=QTableWidgetItem(f"{DF[-1]:.3f}")
                    max1.setTextAlignment(Qt.AlignCenter)
                    self.MedicionTBL.setItem(self.MedicionTBL.rowCount()-1,2,max1)
                    max2=QTableWidgetItem(f"{DF[-2]:.3f}")
                    max2.setTextAlignment(Qt.AlignCenter)
                    self.MedicionTBL.setItem(self.MedicionTBL.rowCount()-1,3,max2)
                    Fecha=QTableWidgetItem(self.FechaIN.text())
                    Fecha.setTextAlignment(Qt.AlignCenter)
                    self.MedicionTBL.setItem(self.MedicionTBL.rowCount()-1,4,Fecha)
                except:
                    QMessageBox.critical(self,"Error","No hay cebolla o esta mal calibrado")
                    distancias=None
                    send="exit\n"                    
                    self.ser.write(send.encode())
                    return None
                send="Ok\n"
                self.ser.write(send.encode())
                respuesta=""
                while True:
                    self._procesar_eventos()
                    if self.emerFlag==True:
                        print("emergencia!!!")
                        send="exit\n"
                        self.ser.write(send.encode())
                        send="exit\n"
                        self.ser.write(send.encode())
                        send="exitM\n"                    
                        self.ser.write(send.encode())
                        return None
                    if self.ser.in_waiting>0:
                        respuesta = self.ser.readline().decode().strip()
                        break
                print(f"{respuesta}")
                if respuesta=="r":
                    print("muestra dejada")
                else:
                    print(f"error: {respuesta}")
                    break
            send="exitM\n"                    
            self.ser.write(send.encode())
        else:
            print(f"else: {respuesta}")
        
    def _procesar_eventos(self):
        QApplication.processEvents()
        if self._cerrando:
            raise CierreSolicitado()

    def _espera_cierre(self, segundos):
        limite=time.monotonic()+segundos
        while True:
            self._procesar_eventos()
            restante=limite-time.monotonic()
            if restante<=0:
                return
            time.sleep(min(0.05,restante))

    def solicitar_apagado(self):
        if self._cerrando:
            return
        respuesta=QMessageBox.question(
            self,"Cerrar y apagar",
            "¿Detener CBOYA y apagar la Raspberry Pi?\\n\\n"
            "No apague el interruptor físico hasta que finalice el apagado.",
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)
        if respuesta!=QMessageBox.Yes:
            return
        self._apagar_raspberry=True
        self._cerrando=True
        self.emerFlag=True
        self.CerrarBTN.setEnabled(False)
        # Si hay una medición/diagnóstico en ejecución, dejar que salga
        # de su método antes de liberar cámara, serial y GPIO.
        if self._camera_exclusive==0:
            QTimer.singleShot(0,self.close)

    def _detener_stm(self):
        if self.ser is None or not self.ser.is_open:
            print("STM no conectada; no se pudo confirmar su parada.")
            return
        # Comandos ya presentes en CBOYAF; no implican apagado eléctrico de STM.
        for comando in ("exit\\n","exit\\n","exitM\\n"):
            try:
                self.ser.write(comando.encode())
            except Exception as exc:
                print(f"Error enviando {comando.strip()}: {exc}")
        try:
            self.ser.flush()
        except Exception as exc:
            print(f"Error vaciando serial: {exc}")
        print("Comandos de parada enviados a STM (sin confirmación de estado).")

    def terminar(self):
        self.emerFlag=True
    def desterminar(self):
        if not self._cerrando:
            self.emerFlag=False
    
    @exclusive_camera
    def diagnosticar(self):
        self.DiagnosticoLBL.setText("")
        self.MenuBTNS[1].setDisabled(True)
        self.MenuBTNS[2].setDisabled(True)
        self.MenuBTNS[2].setStyleSheet(f"outline:none;color:#777777;background-color:{light_color};border-top-right-radius: 40px; border-top-left-radius: 40px; border-bottom-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[3].setDisabled(True)
        self.MenuBTNS[3].setStyleSheet(f"outline:none;color:#777777;background-color:{light_color};border-top-right-radius: 40px; border-top-left-radius: 40px; border: 3px solid {main_color};")
        self._procesar_eventos()
        #diagnostico fisico STM
        self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"Diagnóstico STM:\n")
        try:
            devices=glob.glob('/dev/ttyACM*')
            self.ser=serial.Serial(devices[0],baudrate=2000000,timeout=1)
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSTM conectada fisicamente\n")
        except:
            self.ser=None
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSTM desconectada fisicamente\n")
            return None
        self._procesar_eventos()
        #diagnostico digital STM
        try:
            send="exit\n"
            self.ser.write(send.encode())
            self._espera_cierre(6)
            send="diagnostico\n"
            self.ser.write(send.encode())
            start=time.time()
            response=""
            while time.time() - start < 3:
                if self.ser.in_waiting > 0:
                    response=self.ser.readline().decode().strip()
                    break
                self._espera_cierre(0.1)
            if response == "Pollo":
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSTM bien configurada\n")
            else:
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSTM mal configurada\n")
                return None
        except:
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSTM mal configurada\n")
            return None
        self._procesar_eventos()
        #diagnostico Limit Switches
        self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"Diagnóstico Switches:\n")
        try:
            send="LIM\n"
            self.ser.write(send.encode())
            response=""
            while True:
                if self.ser.in_waiting > 0:
                    response=self.ser.readline().decode().strip()
                    break
            if response == "r":
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSwitches conectados\n")
            else:
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSwitches desconectados\n")
                return None
        except:
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSwitches desconectados\n")
            return None
        self._procesar_eventos()
        #diagnostico Motores
        self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"Diagnóstico Motores:\n")
        try:
            send="MTR\n"
            self.ser.write(send.encode())
            start=time.time()
            response=""
            while time.time() - start < 3:
                if self.ser.in_waiting > 0:
                    response=self.ser.readline().decode().strip()
                    break
                self._espera_cierre(0.1)
            if response == "r1":
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tMotor 1 funcionando\n")
            else:
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tMotor 1 desconectado o descompuesto o encoder 1 desconectado o descompuesto\n")
                return None
            response=self.ser.readline().decode().strip()
            if response == "r2":
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tMotor 2 funcionando\n")
            else:
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tMotor 2 desconectado o descompuesto o encoder 2 desconectado o descompuesto\n")
                return None
        except:
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tMotor 2 desconectado o descompuesto o encoder 2 desconectado o descompuesto\n")
            return None
        self._procesar_eventos()
        #diagnostico HALL
        self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"Diagnóstico Sensor Hall:\n")
        try:
            send="HLL\n"
            self.ser.write(send.encode())
            response=""
            while True:
                if self.ser.in_waiting > 0:
                    response=self.ser.readline().decode().strip()
                    break
            if response == "r":
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSensor Hall funcionando\n")
            else:
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSensor Hall desconectado o descompuesto\n")
                return None
        except:
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSensor Hall desconectado o descompuesto\n")
            return None
        self._procesar_eventos()
        #diagnostico STPR y Presencia
        self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"Diagnóstico Sistema de carrusel:\n")
        try:
            send="STP\n"
            self.ser.write(send.encode())
            response=""
            while True:
                if self.ser.in_waiting > 0:
                    response=self.ser.readline().decode().strip()
                    break
            if response == "rSrP":
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tMotor del carrusel funcionando\n")
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSensor de presencia funcionando\n")   
            elif response == "rSeP":
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSensor de presencia desconectado o descompuesto\n")
                return None
            else:
                self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tMotor del carrusel desconectado o iman perdido\n")
                return None
        except:
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tSensor Hall desconectado o descompuesto\n")
            return None
        self._procesar_eventos()
        #diagnostico camara
        self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"Diagnóstico Camara:\n")
        try:
            if self.picam is None:
                self.picam=Picamera2()
                print(self.picam)
                self.picam.configure(self.picam.create_preview_configuration(main={"format":"RGB888"}))
                self.picam.start()
                self.picam.set_controls({"AfMode":controls.AfModeEnum.Manual})
                self.picam.set_controls({"LensPosition":9.006155967712402})
                self.start_preview()
            else:
                self.picam.stop()
                self.picam.start()
                self.picam.set_controls({"AfMode":controls.AfModeEnum.Manual})
                self.picam.set_controls({"LensPosition":9.006155967712402})
                self.start_preview()
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tCámara conectada\n")
        except Exception as e:
            self.picam=None
            self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"\tCámara desconectada\n")
            print(f"error:{e}")
        send="exit\n"
        self.DiagnosticoLBL.setText(self.DiagnosticoLBL.text()+"-------------------------------------------\n")
        self.ser.write(send.encode())
        self.MenuBTNS[1].setDisabled(False)
        self.MenuBTNS[2].setDisabled(False)
        self.MenuBTNS[2].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color}; border-top-right-radius: 40px;border-top-left-radius: 40px; border-bottom-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[3].setDisabled(False)
        self.MenuBTNS[3].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color}; border-top-right-radius: 40px;border-top-left-radius: 40px; border: 3px solid {main_color};")
            

    def ruta_usb(self):
        usuario=pwd.getpwuid(os.getuid()).pw_name
        return os.path.join("/media",usuario)

    def exportar(self,button):
        carpeta=button.property("ruta_usb")
        if not carpeta or not os.path.ismount(carpeta):
            QMessageBox.warning(self,"Memoria desconectada","La memoria ya no está disponible. Conéctala de nuevo y pulsa Actualizar.")
            self.modo_exportar()
            return
        path=os.path.join(carpeta,"table.csv")
        if os.path.exists(path):
            respuesta=QMessageBox.question(self,"Archivo existente",
                "La memoria ya contiene table.csv. ¿Deseas reemplazarlo?",
                QMessageBox.Yes | QMessageBox.No,QMessageBox.No)
            if respuesta != QMessageBox.Yes:
                return
        try:
            with open(path,mode='w',newline='',encoding='utf-8-sig') as file:
                writer=csv.writer(file)
                headers=[self.MedicionTBL.horizontalHeaderItem(i).text() if self.MedicionTBL.horizontalHeaderItem(i) else "" for i in range(self.MedicionTBL.columnCount())]
                writer.writerow(headers)
                for row in range(self.MedicionTBL.rowCount()):
                    row_data=[]
                    for col in range(self.MedicionTBL.columnCount()):
                        item=self.MedicionTBL.item(row,col)
                        row_data.append(item.text() if item is not None else "")
                    writer.writerow(row_data)
            QMessageBox.information(self,"Exportación finalizada",f"El archivo table.csv se guardó en:\n{path}\n\nAhora puedes expulsar la memoria de forma segura.")
            self.Cuerpo.setCurrentIndex(1)
        except OSError as e:
            QMessageBox.critical(self,"Error al exportar",f"No se pudo guardar el archivo. Comprueba que la memoria siga conectada, tenga espacio y permita escritura.\n\n{e}")
        except Exception as e:
            QMessageBox.critical(self,"Error al exportar",f"No se pudo exportar.\n{e}")

    @exclusive_camera
    def save_config(self):
        metadata=self.picam.capture_metadata()
        if "FocusFoM" in metadata and "LensPosition" in metadata:
            fVal=metadata["LensPosition"]
            print(f"focus: {fVal}")
        self.brightness=self.LuzSLDR.value()
        self.threshold=self.UmbralSLDR.value()
        with open("setup.csv","w",newline="") as file:
                writer=csv.writer(file)
                writer.writerow([self.brightness])
                writer.writerow([self.threshold])
        QMessageBox.information(self,"Guardado exitoso","se haguardado la configuracion")

        
        
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.showNormal()  # Salir del modo pantalla completa
            event.accept()

    def start_preview(self):
        self._preview_requested = True
        if self._camera_exclusive == 0 and self.picam is not None:
            self.liveview_worker.enabled.set()

    def stop_preview(self):
        self._preview_requested = False
        if not self.liveview_worker.pause():
            print('Advertencia: captura de vista previa aun activa')

    def LiveView(self, original, binary):
        # QPixmap solo se crea en el hilo principal de Qt.
        for label, image, width, height in (
            (self.CameraMedLBL, original, 300, 240),
            (self.CameraCaliLBL, original, 240, 192),
            (self.CameraCali2LBL, binary, 240, 192),
        ):
            label.setPixmap(QPixmap.fromImage(image))
            label.setScaledContents(True)
            label.setFixedSize(width, height)

    def _mostrar_pantalla_apagado(self):
        if self._pantalla_apagado is not None:
            return
        panel=QWidget(self)
        panel.setGeometry(self.rect())
        panel.setStyleSheet("background:#005281;color:white;")
        layout=QVBoxLayout(panel)
        layout.setContentsMargins(70,35,70,35)
        layout.setSpacing(12)
        layout.addStretch(1)
        def etiqueta(texto,tamano,negrita=False):
            label=QLabel(texto,panel)
            label.setAlignment(Qt.AlignCenter)
            label.setWordWrap(True)
            label.setFont(QFont("Arial",tamano,QFont.Bold if negrita else QFont.Normal))
            layout.addWidget(label)
            return label
        cabecera=QHBoxLayout()
        cabecera.addStretch()
        logo=QLabel(panel)
        pix=QPixmap(LOGO_CBOYA)
        if not pix.isNull():
            logo.setPixmap(pix.scaled(70,70,Qt.KeepAspectRatio,Qt.SmoothTransformation))
            cabecera.addWidget(logo)
        nombre=QLabel("CBOYA",panel)
        nombre.setFont(QFont("Arial",40,QFont.Bold))
        cabecera.addWidget(nombre)
        cabecera.addStretch()
        layout.addLayout(cabecera)
        etiqueta("APAGANDO EL SISTEMA",32,True)
        etiqueta("Espere un momento, por favor...",21)
        etiqueta("NO APAGUE EL INTERRUPTOR GENERAL TODAVÍA.",23,True)
        etiqueta("Cuando la Raspberry haya terminado de apagarse,\nespere unos segundos y coloque el interruptor físico en OFF.",19)
        etiqueta("Gracias por utilizar CBOYA.",17)
        layout.addStretch(1)
        self._pantalla_apagado=panel
        panel.show()
        panel.raise_()
        QApplication.processEvents()

    def _ordenar_apagado(self):
        # Primero se intenta la autorización de la sesión local; después sudo sin contraseña.
        errores=[]
        for comando in (["systemctl","poweroff"],["sudo","-n","systemctl","poweroff"]):
            try:
                resultado=subprocess.run(comando,capture_output=True,text=True,timeout=8)
                if resultado.returncode==0:
                    print("Solicitud de apagado aceptada. No cortar alimentación hasta finalizar.")
                    return
                errores.append(resultado.stderr.strip() or "Código " + str(resultado.returncode))
            except (OSError,subprocess.TimeoutExpired) as exc:
                errores.append(str(exc))
        detalle="\n".join(errores)
        print("No se pudo apagar Raspberry Pi: " + detalle)
        respuesta=QMessageBox.critical(self,"No se pudo apagar",
            "La Raspberry sigue encendida. NO apague el interruptor general.\n\n"
            "Revise los permisos de apagado.\n"+detalle,
            QMessageBox.Retry|QMessageBox.Close,QMessageBox.Retry)
        if respuesta==QMessageBox.Retry:
            QTimer.singleShot(1000,self._ordenar_apagado)
        else:
            self._permitir_salida=True
            self.close()

    def closeEvent(self, event):
        if self._permitir_salida:
            event.accept()
            return
        if self._apagar_raspberry:
            self._mostrar_pantalla_apagado()
        if self._camera_exclusive:
            # El método activo recibirá la petición y programará otro cierre.
            self._cerrando=True
            self.emerFlag=True
            event.ignore()
            return
        if self._cierre_en_curso:
            event.ignore()
            return
        self._cierre_en_curso=True
        self._cerrando=True
        self.emerFlag=True
        self._detener_stm()
        self._preview_requested=False
        if not self.liveview_worker.shutdown():
            QMessageBox.warning(self,"Cámara",
                "No terminó la vista previa. No se apagará la Raspberry; intenta cerrar nuevamente.")
            self._cierre_en_curso=False
            event.ignore()
            return
        if self.picam is not None:
            try:
                self.picam.stop()
                self.picam.close()
            except Exception as exc:
                print(f"Error cerrando cámara: {exc}")
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception as exc:
                print(f"Error cerrando serial: {exc}")
        for recurso in (self.led,self.emergencia):
            try:
                recurso.close()
            except Exception as exc:
                print(f"Error cerrando GPIO: {exc}")
        if self._apagar_raspberry:
            # Mantener la interfaz visible; Linux terminará el proceso tras la orden.
            event.ignore()
            QTimer.singleShot(10000,self._ordenar_apagado)
            return
        event.accept()

    def estilo_exportacion(self,secundario=False):
        fondo=light_color if secundario else main_color
        texto=main_color if secundario else "white"
        return f"""QPushButton {{background:{fondo};color:{texto};border:2px solid {main_color};border-radius:20px;padding:10px;}}
            QPushButton:pressed {{background:{dark_color};color:white;}}"""

    def modo_exportar(self):
        for i in reversed(range(self.USBLYT.count())):
            item=self.USBLYT.takeAt(i)
            widget=item.widget()
            if widget is not None:
                widget.deleteLater()
        self.Cuerpo.setCurrentIndex(6)
        self.USBLYT.setContentsMargins(60,20,60,20)
        self.USBLYT.setSpacing(12)
        titulo=QLabel("EXPORTAR RESULTADOS",self)
        titulo.setAlignment(Qt.AlignCenter)
        titulo.setFont(QFont(self.font_family,26))
        titulo.setStyleSheet(f"color:{light_color};")
        self.USBLYT.addWidget(titulo)
        estado=QLabel(self)
        estado.setAlignment(Qt.AlignCenter)
        estado.setWordWrap(True)
        estado.setFont(QFont(self.font_family,16))
        estado.setStyleSheet(f"color:{light_color};")
        self.USBLYT.addWidget(estado)
        base=self.ruta_usb()
        dispositivos=[]
        try:
            if os.path.isdir(base):
                for nombre in sorted(os.listdir(base)):
                    if nombre in ("NOD_F446RE1","NOD_F446RE"):
                        continue
                    carpeta=os.path.join(base,nombre)
                    if os.path.ismount(carpeta):
                        dispositivos.append((nombre,carpeta))
            if dispositivos:
                estado.setText("Selecciona la memoria USB donde deseas guardar table.csv:")
            else:
                estado.setText("No se encontró ninguna memoria USB.\nConecta una memoria y pulsa ACTUALIZAR.")
        except OSError as e:
            estado.setText(f"No se pudieron consultar las memorias.\n{e}")
        for nombre,carpeta in dispositivos:
            btn=QPushButton(nombre,self)
            btn.setProperty("ruta_usb",carpeta)
            btn.setFont(QFont(self.font_family,20))
            btn.setMinimumHeight(65)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(self.estilo_exportacion())
            btn.clicked.connect(lambda _,b=btn:self.exportar(b))
            self.USBLYT.addWidget(btn)
        self.USBLYT.addStretch()
        actualizar=QPushButton("ACTUALIZAR",self)
        actualizar.setFont(QFont(self.font_family,18))
        actualizar.setMinimumHeight(60)
        actualizar.setStyleSheet(self.estilo_exportacion(True))
        actualizar.clicked.connect(self.modo_exportar)
        self.USBLYT.addWidget(actualizar)
        cancelar=QPushButton("CANCELAR",self)
        cancelar.setFont(QFont(self.font_family,18))
        cancelar.setMinimumHeight(60)
        cancelar.setStyleSheet(self.estilo_exportacion(True))
        cancelar.clicked.connect(lambda:self.Cuerpo.setCurrentIndex(1))
        self.USBLYT.addWidget(cancelar)

    @exclusive_camera
    def modo_diagnostico(self,button):
        self.MenuBTNS[0].setStyleSheet(f"background-color:{light_color}; border-bottom-right-radius: 40px;")
        self.MenuBTNS[1].setStyleSheet(f"outline:none;color:{light_color};background-color:{main_color};border-top-right-radius: 40px; border-top-left-radius: 40px;")
        self.MenuBTNS[1].setIcon(self.create_colored_icon("media/DiagnosticoICON.png",QColor(light_color)))
        self.MenuBTNS[2].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color};border-top-right-radius: 40px; border-top-left-radius: 40px; border-bottom-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[2].setIcon(self.create_colored_icon("media/MedicionICON.png",QColor(main_color)))
        self.MenuBTNS[3].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color};border-top-right-radius: 40px; border-top-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[3].setIcon(self.create_colored_icon("media/CalibracionICON.png",QColor(main_color)))
        self.Cuerpo.setCurrentIndex(0)
        self.stop_preview()
        if 'self.picam' in globals():
            self.picam.stop()
        
        
    @exclusive_camera
    def modo_medicion(self,button):
        self.MenuBTNS[0].setStyleSheet(f"background-color:{light_color};")
        self.MenuBTNS[1].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color}; border-bottom-right-radius: 40px;border-top-right-radius: 40px; border-top-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[1].setIcon(self.create_colored_icon("media/DiagnosticoICON.png",QColor(main_color)))
        self.MenuBTNS[2].setStyleSheet(f"outline:none;color:{light_color};background-color:{main_color};border-top-right-radius: 40px;border-top-left-radius: 40px;")
        self.MenuBTNS[2].setIcon(self.create_colored_icon("media/MedicionICON.png",QColor(light_color)))
        self.MenuBTNS[3].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color}; border-bottom-left-radius: 40px;border-top-right-radius: 40px; border-top-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[3].setIcon(self.create_colored_icon("media/CalibracionICON.png",QColor(main_color)))
        self.Cuerpo.setCurrentIndex(1)
        self.picam.start()
        self.start_preview()
        
    @exclusive_camera
    def modo_calibracion(self,button):
        self.MenuBTNS[0].setStyleSheet(f"background-color:{light_color};")
        self.MenuBTNS[1].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color};border-top-right-radius: 40px; border-top-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[1].setIcon(self.create_colored_icon("media/DiagnosticoICON.png",QColor(main_color)))
        self.MenuBTNS[2].setStyleSheet(f"outline:none;color:{main_color};background-color:{light_color}; border-bottom-right-radius: 40px;border-top-right-radius: 40px; border-top-left-radius: 40px; border: 3px solid {main_color};")
        self.MenuBTNS[2].setIcon(self.create_colored_icon("media/MedicionICON.png",QColor(main_color)))
        self.MenuBTNS[3].setStyleSheet(f"outline:none;color:{light_color};background-color:{main_color};border-top-right-radius: 40px;border-top-left-radius: 40px;")
        self.MenuBTNS[3].setIcon(self.create_colored_icon("media/CalibracionICON.png",QColor(light_color)))
        self.Cuerpo.setCurrentIndex(2)
        self.picam.start()
        self.start_preview()
        
        
    def create_colored_icon(self, image_path, color):
        pixmap=QPixmap(image_path)
        colored_pixmap=QPixmap(pixmap.size())
        colored_pixmap.fill(Qt.transparent)
        painter=QPainter(colored_pixmap)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.drawPixmap(0,0,pixmap)
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(colored_pixmap.rect(),color)
        painter.end()
        return QIcon(colored_pixmap)
        
if __name__ == "__main__":
    inicio = time.monotonic()
    try:
        window = MainWindow()
    except Exception as exc:
        estado.setText("No se pudo iniciar CBOYA.\\nConecte un teclado y revise la terminal.\\n"+str(exc))
        app.processEvents()
        sys.exit(app.exec_())
    def mostrar_sistema():
        window.showFullScreen()
        window.raise_()
        window.activateWindow()
        splash.close()
    restante=max(0,SPLASH_MIN_MS-int((time.monotonic()-inicio)*1000))
    QTimer.singleShot(restante,mostrar_sistema)
    sys.exit(app.exec_())