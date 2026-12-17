#include <JuceHeader.h>
#include <atomic>
#include <cmath>
using namespace juce;

static File appDir() { return File::getSpecialLocation(File::userHomeDirectory).getChildFile("Library/Application Support/Suno Logic"); }
static var object() { return var(new DynamicObject()); }
static void prop(var& v, const Identifier& k, const var& x) { if (auto* o=v.getDynamicObject()) o->setProperty(k,x); }
static var get(const var& v, const char* k) { return v.getProperty(Identifier(k),{}); }

class Processor final : public AudioProcessor {
public:
    Processor() : AudioProcessor(BusesProperties().withInput("Input", AudioChannelSet::stereo(), true).withOutput("Output", AudioChannelSet::stereo(),true)), folder(appDir().getChildFile("Sessions").getChildFile(Uuid().toString())) { folder.createDirectory(); }
    const String getName() const override { return "Suno Logic"; }
    bool acceptsMidi() const override { return false; }
    bool producesMidi() const override { return false; }
    double getTailLengthSeconds() const override { return 0; }
    bool hasEditor() const override { return true; }
    AudioProcessorEditor* createEditor() override;
    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram(int) override {}
    const String getProgramName(int) override { return {}; }
    void changeProgramName(int,const String&) override {}
    bool isBusesLayoutSupported(const BusesLayout& b) const override { auto x=b.getMainInputChannelSet(); return (x==AudioChannelSet::mono() || x==AudioChannelSet::stereo()) && x==b.getMainOutputChannelSet(); }
    void prepareToPlay(double sr,int) override {
        // prepareToPlay is outside processing; do not resize in processBlock.
        captureState.store(0); sampleRate.store(sr); data.setSize(2,(int)std::ceil(sr*60.0)); data.clear(); written.store(0);
    }
    void releaseResources() override { if(captureState.load()==1 || captureState.load()==3) captureState.store(2); }
    void processBlock(AudioBuffer<float>& buffer,MidiBuffer&) override {
        ScopedNoDenormals no;
        bool playing=false;
        if(auto* p=getPlayHead()) if(auto pos=p->getPosition()) {
            if(auto b=pos->getBpm()) tempo.store(*b);
            if(auto t=pos->getTimeSignature()) { meter.store(t->numerator); denominator.store(t->denominator); }
            playing=pos->getIsPlaying();
        }
        // 0 idle; 1 recording; 2 completed; 3 armed; 4 stop requested.
        int st=captureState.load(std::memory_order_acquire);
        if(st==3 && playing) { int armed=3; if(captureState.compare_exchange_strong(armed,1)) st=1; else st=armed; }
        if(st==4) { captureState.store(2,std::memory_order_release); return; }
        if(st!=1) return;
        int start=written.load(std::memory_order_relaxed);
        int count=jmin(buffer.getNumSamples(), jmin(target.load(),data.getNumSamples())-start);
        if(count>0 && buffer.getNumChannels()>0) {
            for(int ch=0;ch<2;++ch) data.copyFrom(ch,start,buffer,jmin(ch,buffer.getNumChannels()-1),0,count);
            written.store(start+count,std::memory_order_release);
        }
        if(count<=0 || start+count>=target.load() || !playing) captureState.store(2,std::memory_order_release);
        // Transparent pass-through; never change the original signal.
    }
    bool arm(int bars,double bpm,int num,int den) {
        int s=captureState.load(); if(s==1||s==3||s==4||data.getNumSamples()==0) return false;
        double n=sampleRate.load()*bars*num*4.0/den*60.0/bpm;
        if(n>data.getNumSamples() || n<1) return false;
        written.store(0); target.store((int)std::llround(n)); captureState.store(3,std::memory_order_release); return true;
    }
    void stopCapture() { auto s=captureState.load(); if(s==3) { if(captureState.compare_exchange_strong(s,2)) return; } if(s==1) captureState.compare_exchange_strong(s,4); }
    bool saveCapture(File destination) {
        if(captureState.load(std::memory_order_acquire)!=2 || written.load()<=0) return false;
        destination.deleteFile(); auto stream=destination.createOutputStream(); if(!stream) return false;
        WavAudioFormat fmt; std::unique_ptr<AudioFormatWriter> writer(fmt.createWriterFor(stream.get(),sampleRate.load(),2,24,{},0)); if(!writer) return false;
        stream.release(); bool ok=writer->writeFromAudioSampleBuffer(data,0,written.load()); writer.reset(); return ok;
    }
    void getStateInformation(MemoryBlock& out) override { const ScopedLock lock(settingsLock); auto text=JSON::toString(settings); out.replaceAll(text.toRawUTF8(),text.getNumBytesAsUTF8()); }
    void setStateInformation(const void* bytes,int n) override { auto x=JSON::parse(String::fromUTF8((const char*)bytes,n)); if(x.isObject()) { const ScopedLock lock(settingsLock); settings=x; } }
    var readSettings() { const ScopedLock lock(settingsLock); return settings; }
    void writeSettings(var v) { const ScopedLock lock(settingsLock); settings=std::move(v); }
    std::atomic<double> tempo{120},sampleRate{44100};
    std::atomic<int> meter{4},denominator{4},captureState{0},written{0},target{0};
    AudioBuffer<float> data;
    File folder;
    CriticalSection settingsLock;
    var settings=object();
    std::unique_ptr<ChildProcess> child;
    File response;
    String status="Connect Suno to begin.";
    var lastResult;
    bool launch(var req) {
        if(child && child->isRunning()) return false;
        auto root=appDir(); auto python=root.getChildFile("python-path.txt").loadFileAsString().trim(); auto script=root.getChildFile("suno_bridge.py");
        if(python.isEmpty() || !script.existsAsFile()) { status="Bridge not installed. Run Build-and-Install.command."; return false; }
        auto id=Uuid().toString(); prop(req,"request_id",id); prop(req,"output_dir",folder.getFullPathName());
        auto request=folder.getChildFile(id+".request.json"); response=folder.getChildFile(id+".response.json");
        if(!request.replaceWithText(JSON::toString(req))) { status="Cannot save job."; return false; }
        child=std::make_unique<ChildProcess>();
        if(!child->start(StringArray{python,script.getFullPathName(),request.getFullPathName(),response.getFullPathName()},0)) {child.reset();status="Cannot launch bridge.";return false;}
        status="Suno: "+get(req,"action").toString()+" in progress. You can keep working."; return true;
    }
    bool poll() {
        if(!child || child->isRunning()) return false;
        child.reset(); lastResult=JSON::parse(response.loadFileAsString());
        status=get(lastResult,"message").toString(); if(status.isEmpty()) status="Bridge exited without a result. Check installation; do not blindly repeat paid jobs."; return true;
    }
    bool busy() const { return child!=nullptr; }
};

class FileDragButton final : public TextButton {
public:
    explicit FileDragButton(const String& name):TextButton(name) {}
    File file;
    void mouseDown(const MouseEvent& e) override { started=false;TextButton::mouseDown(e); }
    void mouseDrag(const MouseEvent& e) override {
        if(!started && e.getDistanceFromDragStart()>5 && file.existsAsFile()) {
            started=true; DragAndDropContainer::performExternalDragDropOfFiles(StringArray{file.getFullPathName()},false,this);
        }
        TextButton::mouseDrag(e);
    }
private: bool started=false;
};

class Editor final : public AudioProcessorEditor, private Timer {
public:
    explicit Editor(Processor& processor):AudioProcessorEditor(processor), p(processor) {
        setSize(760,550);
        title.setText("SUNO LOGIC  /  0.1",dontSendNotification); title.setFont(Font(23.0f,Font::bold));
        subtitle.setText("Audio Unit • Independent Suno connection • MIDI first",dontSendNotification);
        for(auto* l:{&title,&subtitle,&host,&referenceInfo,&status,&instrumentLabel,&keyLabel,&barsLabel,&modeLabel,&descriptionLabel,&takeLabel}) addAndMakeVisible(*l);
        instrumentLabel.setText("Instrument",dontSendNotification); keyLabel.setText("Key",dontSendNotification); barsLabel.setText("Bars",dontSendNotification); modeLabel.setText("Mode",dontSendNotification); descriptionLabel.setText("Musical direction / chords",dontSendNotification); takeLabel.setText("Generated takes",dontSendNotification);
        instrument.setText("Violin"); description.setMultiLine(true); description.setReturnKeyStartsNewLine(true); description.setText("Expressive legato. Follow the reference harmony and leave space for the main melody.");
        for(auto* c:{&instrument,&description}) addAndMakeVisible(*c);
        StringArray keys{"Auto / reference","C","C#","D","D#","E","F","F#","G","G#","A","A#","B","Cm","C#m","Dm","D#m","Em","Fm","F#m","Gm","G#m","Am","A#m","Bm"}; key.addItemList(keys,1); key.setSelectedId(1);
        for(int b:{1,2,4,8,16,32,64}) bars.addItem(String(b),b); bars.setSelectedId(8);
        mode.addItem("Reference part (experimental)",1); mode.addItem("Loop (tempo / key)",2); mode.addItem("Full part (prompt)",3); mode.addItem("One-shot",4); mode.setSelectedId(1);
        for(auto* c:{&key,&bars,&mode,&take}) addAndMakeVisible(*c);
        for(auto* b:{&connect,&capture,&stop,&import,&generate,&preview,&midi,&wav,&recover,&analyze}) addAndMakeVisible(*b); addAndMakeVisible(dragMidi); addAndMakeVisible(dragWav);
        connect.onClick=[this]{ run("connect"); };
        capture.onClick=[this]{ if(p.arm(bars.getSelectedId(),p.tempo.load(),p.meter.load(),p.denominator.load())) { ref=File(); captureSaved=false; p.status="Armed. Start Logic at the beginning of the desired range (not an automatic Cycle selection)."; } else p.status="Cannot arm. Stop existing capture or choose a segment under 60 seconds."; };
        stop.onClick=[this]{ p.stopCapture(); };
        import.onClick=[this]{ chooser=std::make_unique<FileChooser>("Choose your own audio reference",File(),"*.wav;*.aiff;*.aif;*.mp3;*.flac;*.m4a"); Component::SafePointer<Editor> safe(this); chooser->launchAsync(FileBrowserComponent::openMode|FileBrowserComponent::canSelectFiles,[safe](const FileChooser& f){ if(safe && f.getResult().existsAsFile()) { safe->ref=f.getResult();safe->captureSaved=true;safe->p.status="Reference selected."; } }); };
        generate.onClick=[this]{ auto request=object(); prop(request,"action","generate"); prop(request,"instrument",instrument.getText());prop(request,"description",description.getText());prop(request,"bpm",(int)std::lround(p.tempo.load()));prop(request,"meter",p.meter.load());prop(request,"denominator",p.denominator.load());prop(request,"bars",bars.getSelectedId());prop(request,"key",key.getSelectedId()==1?String():key.getText());
            int m=mode.getSelectedId();prop(request,"mode",m==1?"reference":m==2?"loop":m==3?"track":"sample"); if(m==1){if(!ref.existsAsFile()){p.status="Capture or import a reference first.";return;}prop(request,"reference",ref.getFullPathName());} p.launch(request); };
        take.onChange=[this]{ updateSelection(); };
        preview.onClick=[this]{ auto s=get(selected(),"song_url").toString(); if(s.startsWith("https://suno.com/")) URL(s).launchInDefaultBrowser(); };
        midi.onClick=[this]{ runSelected("midi",false); };
        wav.onClick=[this]{ runSelected("wav",false); };
        dragMidi.onClick=[this]{ if(midiFile.existsAsFile()) midiFile.revealToUser(); }; dragWav.onClick=[this]{ if(wavFile.existsAsFile()) wavFile.revealToUser(); };
        analyze.onClick=[this]{ runSelected("analysis",false); };
        recover.onClick=[this]{ auto x=JSON::parse(p.folder.getChildFile("last_generation.json").loadFileAsString()); auto ids=get(x,"ids"); if(auto* a=ids.getArray()) if(a->size()>0){auto r=object();prop(r,"action","retrieve");prop(r,"clip_id",a->getReference(0));p.launch(r);} };
        auto saved=p.readSettings(); if(get(saved,"instrument").isString()) instrument.setText(get(saved,"instrument").toString()); if(get(saved,"description").isString()) description.setText(get(saved,"description").toString());
        if(get(saved,"key").isInt()) key.setSelectedId((int)get(saved,"key")); if(get(saved,"bars").isInt()) bars.setSelectedId((int)get(saved,"bars")); if(get(saved,"mode").isInt()) mode.setSelectedId((int)get(saved,"mode"));
        if(get(saved,"reference").toString().isNotEmpty()) {ref=File(get(saved,"reference").toString());captureSaved=ref.existsAsFile();}
        auto session=get(saved,"session").toString(); if((session.length()==32 || session.length()==36) && session.containsOnly("0123456789abcdefABCDEF-")) {auto old=appDir().getChildFile("Sessions").getChildFile(session);if(old.isDirectory())p.folder=old;}
        auto savedClips=get(saved,"clips"); if(savedClips.isArray() && !get(p.lastResult,"clips").isArray()) {auto r=object();prop(r,"clips",savedClips);applyResult(r);take.setSelectedId((int)get(saved,"take"));updateSelection();}
        if(get(p.lastResult,"clips").isArray()) applyResult(p.lastResult); startTimerHz(8);
    }
    ~Editor() override { stopTimer(); persist(); }
    void paint(Graphics& g) override {g.fillAll(Colour(0xff171a20));g.setColour(Colour(0xff343b47));g.drawHorizontalLine(76,20,740);g.drawHorizontalLine(307,20,740);g.drawHorizontalLine(424,20,740);}
    void resized() override {
        title.setBounds(20,12,420,30);subtitle.setBounds(20,42,480,23);connect.setBounds(560,23,180,36);
        host.setBounds(20,80,720,25);capture.setBounds(20,112,145,32);stop.setBounds(172,112,100,32);import.setBounds(280,112,148,32);referenceInfo.setBounds(20,148,720,24);
        instrumentLabel.setBounds(20,174,250,20);keyLabel.setBounds(276,174,120,20);barsLabel.setBounds(402,174,75,20);modeLabel.setBounds(483,174,257,20);
        instrument.setBounds(20,194,250,30);key.setBounds(276,194,120,30);bars.setBounds(402,194,75,30);mode.setBounds(483,194,257,30);
        descriptionLabel.setBounds(20,227,720,20);description.setBounds(20,247,720,53);
        generate.setBounds(20,318,220,38);recover.setBounds(248,318,170,38);takeLabel.setBounds(20,360,170,22);take.setBounds(20,382,420,32);preview.setBounds(448,382,140,32);analyze.setBounds(596,382,144,32);
        midi.setBounds(20,435,170,33);dragMidi.setBounds(196,435,165,33);wav.setBounds(378,435,170,33);dragWav.setBounds(554,435,186,33);status.setBounds(20,474,720,70);
    }
private:
    Processor& p;
    Label title,subtitle,host,referenceInfo,status,instrumentLabel,keyLabel,barsLabel,modeLabel,descriptionLabel,takeLabel;
    TextEditor instrument,description;
    ComboBox key,bars,mode,take;
    TextButton connect{"Connect Suno"},capture{"Arm capture"},stop{"Stop capture"},import{"Import reference"},generate{"Generate (credits)"},preview{"Open preview"},midi{"Get MIDI (credits)"},wav{"Get WAV"},recover{"Recover last take"},analyze{"Analyze take"};
    FileDragButton dragMidi{"Drag MIDI to Logic"},dragWav{"Drag WAV to Logic"};
    File ref,midiFile,wavFile; bool captureSaved=false;
    var clips;
    std::unique_ptr<FileChooser> chooser;
    var selected() { if(auto* a=clips.getArray()){int i=take.getSelectedId()-1;if(isPositiveAndBelow(i,a->size())) return a->getReference(i);}return {}; }
    void persist(){auto s=object();prop(s,"instrument",instrument.getText());prop(s,"description",description.getText());prop(s,"key",key.getSelectedId());prop(s,"bars",bars.getSelectedId());prop(s,"mode",mode.getSelectedId());prop(s,"reference",ref.getFullPathName());prop(s,"session",p.folder.getFileName());prop(s,"clips",clips);prop(s,"take",take.getSelectedId());p.writeSettings(s);}
    void updateSelection(){auto id=get(selected(),"id").toString();if(id.isEmpty()){midiFile=File();wavFile=File();return;}midiFile=p.folder.getChildFile(id+".mid");wavFile=p.folder.getChildFile(id+".wav");}
    void run(String action){auto r=object();prop(r,"action",action);p.launch(r);}
    void runSelected(String action,bool confirmed){auto id=get(selected(),"id").toString();if(id.isEmpty()){p.status="Select a finished take first.";return;} auto r=object();prop(r,"action",action);prop(r,"clip_id",id);prop(r,"confirm_download",confirmed);p.launch(r);}
    void applyResult(const var& r){
        auto incoming=get(r,"clips"); if(auto* a=incoming.getArray()) {
            clips=incoming; take.clear(dontSendNotification); int i=0; for(auto& clip:*a){auto name=get(clip,"title").toString();++i;take.addItem(String(i)+" • "+(name.isEmpty()?get(clip,"id").toString():name)+" • "+get(clip,"status").toString(),i);} if(i>0)take.setSelectedId(1,dontSendNotification);updateSelection();
        }
        if(get(r,"midi").isString()) midiFile=File(get(r,"midi").toString()); if(get(r,"wav").isString())wavFile=File(get(r,"wav").toString());
        if(get(r,"analysis").isObject()) { auto a=get(r,"analysis"); p.status="Analysis: "+get(a,"status").toString()+" | BPM "+get(a,"bpm").toString()+" | Key "+get(a,"key").toString(); }
        if((bool)get(r,"requires_credit")) {Component::SafePointer<Editor> safe(this);AlertWindow::showOkCancelBox(AlertWindow::QuestionIcon,"Download WAV","Suno requires one separate download credit. Spend it?","Download","Cancel",this,ModalCallbackFunction::create([safe](int n){if(safe && n==1) safe->runSelected("wav",true);}));}
    }
    void timerCallback() override {
        host.setText(String(p.tempo.load(),1)+" BPM   |   "+String(p.meter.load())+"/"+String(p.denominator.load())+"   |   Host tempo (latest reported)",dontSendNotification);
        int state=p.captureState.load(); if(state==2 && !captureSaved && p.written.load()>0){auto f=p.folder.getChildFile("Reference-"+Uuid().toString()+".wav");captureSaved=true;if(p.saveCapture(f)){ref=f;p.status="Reference captured.";}else p.status="Capture save failed.";}
        referenceInfo.setText((state==1||state==3?String(state==3?"Armed — start transport":"Capturing ")+String(p.written.load()/p.sampleRate.load(),1)+" s":ref.existsAsFile()?"Reference: "+ref.getFileName():"No audio reference. Import or capture."),dontSendNotification);
        if(p.poll()) applyResult(p.lastResult);
        bool busy=p.busy(); bool recording=state==1||state==3||state==4;bool ready=get(selected(),"status").toString()=="complete";
        connect.setEnabled(!busy);generate.setEnabled(!busy&&!recording);capture.setEnabled(!busy&&!recording);stop.setEnabled(recording);import.setEnabled(!busy&&!recording);recover.setEnabled(!busy);take.setEnabled(!busy);preview.setEnabled(get(selected(),"song_url").toString().isNotEmpty());midi.setEnabled(!busy&&ready);wav.setEnabled(!busy&&ready);analyze.setEnabled(!busy&&ready);dragMidi.file=midiFile;dragWav.file=wavFile;dragMidi.setEnabled(midiFile.existsAsFile());dragWav.setEnabled(wavFile.existsAsFile());status.setText(p.status,dontSendNotification);persist();
    }
};
AudioProcessorEditor* Processor::createEditor(){return new Editor(*this);}
AudioProcessor* JUCE_CALLTYPE createPluginFilter(){return new Processor();}
